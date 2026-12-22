"""Таблицы, документы и черновики: всё, что увидит сотрудник."""

from __future__ import annotations

from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

from kuam_core.contract import Draft, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.tables import number, plural

from .rules import decimal
from .study import Groups, Line, Measure, Score
from .survey import Survey

COMMISSION = "Комиссия по качеству"
MAX_TASKS = 3                   # поручения готовятся по самым частым темам без решения
MONTHS_RU = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь",
             "декабрь")
MONTHS_KK = ("қаңтар", "ақпан", "наурыз", "сәуір", "мамыр", "маусым", "шілде", "тамыз", "қыркүйек", "қазан", "қараша",
             "желтоқсан")
PAGE_RU, PAGE_KK = "Вы сказали — мы сделали", "Сіз айттыңыз — біз орындадық"
QUOTE_WARNING = "Прочитайте цитаты до пересылки отчёта: по содержанию иногда можно узнать человека и без имени."


def rounded(value: Fraction | None, digits: int = 1) -> Decimal | str:
    return "—" if value is None else decimal(value).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP)


def signed(value: Fraction, digits: int = 1) -> str:
    return f"{'+' if value > 0 else '−' if value < 0 else ''}{number(abs(decimal(value)), digits)}"


def students(n: int) -> str:
    return plural(n, "студент", "студента", "студентов")


def measure_state(line: Line, checked: bool) -> str:
    if not line.theme.needs_action:
        return "не нужна"
    if not checked:
        return "не проверено"
    return "; ".join(f"{m.text} — {m.status}" for m in line.measures) or ("решения нет" if line.now else "—")


def on_page(line: Line) -> list[Measure]:
    return [m for m in line.measures if m.publish] if line.now else []


# ---------- таблицы ----------
def themes_table(found: list[Line], rare: int, minimum: int, checked: bool, compared: bool) -> Table:
    note = ("Доля — от студентов, которые что-то написали. Один студент мог назвать несколько тем. "
            "Упоминание темы — не всегда жалоба. П. п. — процентные пункты.")
    if not compared:
        note += " Сравнить с прошлым опросом не с чем."
    if rare:
        note += f" Скрыто тем: {rare}. Каждую из них назвали меньше {minimum} студентов."
    return Table("Темы и меры", ["Тема", "Студентов", "Доля, %", "Было, %", "Изменение, п. п.", "Мера",
                                 "В проекте страницы"],
                 [[x.theme.name, x.now, rounded(x.share), rounded(x.before), rounded(x.change),
                   measure_state(x, checked), "да" if on_page(x) else "нет"] for x in found], note)


def scores_table(found: list[Score], minimum: int, compared: bool) -> Table:
    def cells(count: int, mean: Fraction | None) -> list:
        return [f"меньше {minimum}" if 0 < count < minimum else count or "—", rounded(mean, 2)]
    return Table("Оценки по шкале 1–5",
                 ["Вопрос", "Ответов", "Средняя", "Ответов раньше", "Средняя раньше", "Изменение"],
                 [[s.question.title, *cells(s.count, s.mean), *cells(s.count_before, s.mean_before),
                   "не сравнивается" if s.change is None else rounded(s.change, 2)] for s in found],
                 "Сравниваются только вопросы, которые были в прошлой анкете с тем же заголовком." if compared else "")


def languages_table(survey: Survey) -> Table:
    total = Counter(p.language for p in survey.parts())
    missed = Counter(p.language for p in survey.parts() if not p.themes)
    rows = [[name, n, n - missed[name], missed[name], rounded(Fraction(missed[name] * 100, n))]
            for name, n in sorted(total.items(), key=lambda item: -item[1])]
    if n := sum(total.values()):
        lost = sum(missed.values())
        rows.append(["всего", n, n - lost, lost, rounded(Fraction(lost * 100, n))])
    return Table("Сколько ответов распознано",
                 ["Язык ответа", "Ответов с текстом", "Распознано", "Не распознано", "Не распознано, %"], rows,
                 "Язык определён по самому ответу. Прочерки и знаки без букв ответом не считаются.")


def groups_table(found: list[Groups], minimum: int, limit: int | None = 4) -> Table:
    questions = list(found[0].means) if found else []
    more = " Остальные вопросы — в файле XLSX." if questions[:limit] != questions else ""
    return Table("Оценки по группам", ["Разрез", "Группа", "Анкет", *questions[:limit]],
                 [[g.title, name, size, *(_mean(g.means[q][name]) for q in questions[:limit])]
                  for g in found for name, size in g.sizes.items()],
                 hidden_note(minimum) + more)


def hidden_note(minimum: int) -> str:
    return (f"Группы меньше {minimum} студентов скрыты. Вместе с малой группой скрыта ещё хотя бы одна: "
            "иначе малую можно вычислить вычитанием.")


def _mean(value: Fraction | str) -> Decimal | str:
    return value if isinstance(value, str) else rounded(value, 2)


def questions_table(survey: Survey) -> Table:
    return Table("Как агент понял анкету", ["№", "Колонка", "Вид", "Почему"],
                 [[q.index + 1, q.title, q.kind, q.why] for q in survey.questions],
                 "Если вид определён неверно, приложите файл разметки: заголовок колонки, вид, короткое название.")


def save_workbook(path: Path, tables: list[Table], found: list[Groups], survey: Survey, problems: list,
                  minimum: int) -> Path:
    unknown = [[p.row, p.language, p.clean.text if p.quotable else "прочитайте в анкете: возможно, назван человек"]
               for p in survey.parts() if not p.themes and not p.signals]
    themes = [[g.title, name, t, v] for g in found for t, row in g.themes.items() for name, v in row.items()]
    check = [[p.row, survey.title(p.question), "; ".join(p.clean.reasons)] for p in survey.parts()
             if p.clean.reasons and not p.signals]
    return save_xlsx(path, [
        *tables,
        Table("Темы по группам", ["Разрез", "Группа", "Тема", "Студентов"], themes, hidden_note(minimum)),
        Table("Не распознано", ["Строка анкеты", "Язык", "Ответ"], unknown,
              "Прочитайте и дополните словарь тем. Ответы из закрытого списка здесь не показаны."),
        Table("Прочитать до цитирования", ["Строка анкеты", "Вопрос", "Причина"], check,
              "Эти ответы посчитаны, но в отчёте не цитируются и в ИИ не передаются. Жалобу на человека передайте "
              "уполномоченному сотруднику."),
        Table("Не разобрано", ["Файл", "Строка", "Колонка", "Что не так"], problems)], "Голос студента")


def save_closed(path: Path, survey: Survey) -> Path:
    months = {f.row: f.month for f in survey.forms}
    return save_xlsx(path, [Table(
        "Закрытый список", ["Строка анкеты", "Признак", "Месяц", "Вопрос", "Ответ без имён"],
        [[p.row, "; ".join(p.signals), months[p.row] or "—", survey.title(p.question), p.clean.text]
         for p in survey.parts() if p.signals],
        f"Файл анкеты: {survey.name}. Отбор идёт по словам, поэтому возможны лишние строки и пропуски. "
        "Узнанные имена скрыты: полный текст — в указанной строке анкеты.")], "Только для уполномоченного сотрудника")


# ---------- документы ----------
def save_report(path: Path, summary: str, survey: Survey, found: list[Line], tables: list[Table]) -> Path:
    sections: list[tuple[str, list]] = [
        ("Главное", [summary, f"Период: {survey.period(MONTHS_RU) or 'не указан'}. Файл: {survey.name}."]),
        (tables[0].title, [tables[0].note, tables[0]])]
    for line in (x for x in found if x.now and x.theme.needs_action):
        text = f"Тему назвали {students(line.now)}: {number(decimal(line.share))} % тех, кто написал ответ."
        if line.change is not None:
            text += f" Изменение к прошлому опросу: {signed(line.change)} п. п."
        sections.append((line.theme.name, [text, *(f"«{p.clean.text}»" for p in line.quotes)]))
    sections += [(t.title, [t.note, t] if t.note else [t]) for t in tables[1:] if t.rows]
    return save_docx(path, "Что сказали студенты: отчёт по опросу", sections, QUOTE_WARNING)


def page(found: list[Line], survey: Survey, kazakh: bool) -> list[str]:
    """Абзацы публичной страницы: только темы с мерами, разрешёнными к публикации. Без цитат и малых чисел."""
    count, period = len(survey.forms), in_brackets(survey.period(MONTHS_KK if kazakh else MONTHS_RU))
    text = [f"Сауалнамаға қатысқандарға рақмет: {count} сауалнама толтырылды{period}." if kazakh else
            f"Спасибо всем, кто ответил. Анкет: {count}{period}."]
    for line in (x for x in found if on_page(x)):
        rows = [f"Сіз айттыңыз: «{line.theme.name_kk}» тақырыбын {line.now} студент көтерді." if kazakh else
                f"Вы сказали: тему «{line.theme.name}» назвали {students(line.now)}."]
        for m in on_page(line):
            due = "" if m.done or not m.due else f" Мерзімі: {m.due}." if kazakh else f" Срок: {m.due}."
            if kazakh:
                did = "Біз орындадық" if m.done else "Біз шешім қабылдадық"
                measure = m.text_kk or f"[қазақ тіліне аудару керек] {m.text}"
            else:
                did, measure = "Мы сделали" if m.done else "Мы решили", m.text
            rows.append(f"{did}: {measure.rstrip('.')}.{due}")
        text.append("\n".join(rows))
    return text


def in_brackets(period: str) -> str:
    return f" ({period})" if period else ""


def save_page(path: Path, found: list[Line], survey: Survey) -> Path:
    return save_docx(path, "Проект страницы для сайта", [
        (PAGE_RU, page(found, survey, False)), (PAGE_KK, page(found, survey, True))],
        "Проект. Публикует ответственный сотрудник после проверки. Казахский текст вычитывает носитель языка.")


# ---------- черновики ----------
def drafts(found: list[Line], survey: Survey, checked: bool, owner: str) -> list[Draft]:
    result = []
    if closed := sum(bool(p.signals) for p in survey.parts()):
        result.append(Draft(
            "task", "Прочитать ответы из закрытого списка",
            f"Ответов с признаками угрозы или жалобы на сотрудника: {closed}. Откройте файл «Закрытый список» "
            "и прочитайте полный текст в указанных строках анкеты. Решите, нужна ли помощь или проверка. "
            "Показывайте эти ответы только тем, кто будет с ними работать.",
            owner, "Слова-признаки в ответах. Сами ответы есть только в закрытом файле"))
    if ready := sum(len(on_page(x)) for x in found):
        result += [Draft("document", f"Страница «{title}»", "\n\n".join(page(found, survey, kazakh)),
                         "Ответственный за публикацию", f"Мер с отметкой «Можно публиковать: да» — {ready}")
                   for title, kazakh in ((PAGE_RU, False), (PAGE_KK, True))]
    waiting = [x for x in found if x.open and x.now]
    if waiting and not checked:
        names = "\n".join(f"— {x.theme.name}: {students(x.now)}" for x in waiting)
        result.append(Draft("task", "Заполнить таблицу мер по темам студентов",
                            f"Студенты назвали темы:\n{names}\n\nПо каждой теме укажите, что решено, подразделение, "
                            "срок, статус и можно ли публиковать.", COMMISSION, "Таблица мер к анкете не приложена"))
        waiting = []
    for x in waiting[:MAX_TASKS]:
        examples = "\n".join(f"— «{p.clean.text}»" for p in x.quotes[:2])
        result.append(Draft(
            "task", f"Предложить решение по теме «{x.theme.name}»",
            f"В опросе{in_brackets(survey.period(MONTHS_RU))} тему «{x.theme.name}» назвали {students(x.now)}.\n"
            + (f"Примеры:\n{examples}\n" if examples else "")
            + "\nПредложите меру, ответственного и срок. Если изменить ничего нельзя, коротко напишите почему: "
              "студенты ждут ответа.",
            x.theme.unit or COMMISSION, f"Тему назвали {students(x.now)}, в таблице мер решения нет"))
    return result
