"""Проверка договоров до подписи: пустые места, расхождения сумм и дат, отсутствующие условия, календарь сроков."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from kuam_core.contract import Agent, Column, Context, Finding, InputError, InputSpec, Manifest, Param, Result
from kuam_core.tables import ROW, norm, read_table, to_text

from . import demo, rules
from .reading import FREE, LEASE, SERVICES, SUPPLY, TEACHING, WORKS, Contract, read_contract
from .report import OWNER, Checked, Report

CONDITIONS = (
    Column("title", "Условие", ("обязательное условие", "шарт", "міндетті шарт")),
    Column("signs", "Признаки в тексте", ("признаки", "слова", "слова в тексте", "белгілері")),
    Column("kinds", "Виды договоров", ("вид договора", "для каких договоров", "шарт түрлері"), required=False),
    Column("severity", "Важность", ("маңыздылығы",), required=False),
    Column("fix", "Предложить", ("предложение", "что предложить", "ұсыныс"), required=False),
    Column("basis", "Основание", ("источник", "норма", "негіздеме"), required=False),
)
_LEVELS = {"высокая": "high", "средняя": "medium", "низкая": "low", "": "medium"}
_KINDS = (SUPPLY, WORKS, SERVICES, LEASE, TEACHING, FREE)


class ContractCheck(Agent):
    manifest = Manifest(
        key="contract_check", order=12, name_ru="Проверка договоров", name_kk="Шарттарды тексеру",
        tagline="Находит в проекте договора пустые места и расхождения, собирает календарь сроков",
        problem="В договоре много мелочей, которые нужно сверить до подписи: суммы цифрами и прописью, строки "
                "спецификации, даты, названия сторон. Первое чтение по одному списку занимает время юриста, которое "
                "полезнее потратить на сами условия.",
        owner=OWNER, trigger="Когда пришёл проект договора, до визы юриста",
        steps=("Читает договоры и находит номер, вид, стороны, сумму, срок и спецификацию",
               "Сверяет числа цифрами и прописью, строки спецификации, итог и сумму договора",
               "Ищет пустые места, но не трогает линии для подписи, номер и дату",
               "Сверяет порядок дат, размер предоплаты и названия сторон в начале и в реквизитах",
               "Проверяет по списку юриста, есть ли обязательные условия для этого вида договора",
               "Считает последний день для отказа от автоматического продления и собирает календарь"),
        outputs=("Протокол замечаний: пункт, цитата, предложение, DOCX", "Календарь сроков, XLSX",
                 "Письма с замечаниями, черновики", "Таблица: что в каждом договоре сошлось"),
        ai_role="Не используется. Все проверки делают правила: результат одинаков при каждом запуске, а тексты "
                "договоров не покидают сервер вуза.",
        human_decision="Юрист читает договор, решает, какие замечания принять, и визирует его. "
                       "Письма отправляет сотрудник.",
        analog="Калифорнийский университет в Сан-Диего: Contract Review, проверка договоров в отделе закупок",
        analog_url="https://tritonai.ucsd.edu/use-cases/contract-review.html",
        analog_result="По данным вуза, проверка типовых соглашений занимает в среднем 11 минут вместо 120. Там "
                      "формулировки сравнивает ИИ. Наш агент делает арифметическую часть, поэтому эти цифры на него не"
                      " переносятся.",
        inputs=(InputSpec("contracts", "Проекты договоров",
                          "Один или несколько файлов, каждый договор вместе с приложениями. Лучше DOCX: в PDF и TXT "
                          "не видны графы спецификации. Скан без текста не подойдёт",
                          (".docx", ".pdf", ".txt"), multiple=True),
                InputSpec("checklist", "Список обязательных условий",
                          "Условие, признаки в тексте, виды договоров, важность. Без файла работает встроенный список",
                          (".xlsx", ".csv"), required=False, columns=CONDITIONS)),
        params=(Param("remind", "За сколько дней напоминать о сроке", "14", "Целое число дней", "number", 0, 365),),
        data="internal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return {"contracts": demo.contracts(folder)}

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        if not params["remind"].isdigit():
            raise InputError(f"«За сколько дней напоминать о сроке»: нужно целое число, а указано «{params['remind']}».")
        own = inputs.get("checklist")
        conditions = read_conditions(own[0] if own else Path(__file__).with_name("conditions.csv"))
        report, texts = Report(ctx.today, int(params["remind"]), ctx.norms), {}
        for key in (*rules.NORMS, *(c.norm for c in conditions)):       # в результате видно все применённые правила
            report.basis(key)
        errors = []
        for path in inputs["contracts"]:
            try:
                contract = read_contract(path)
            except InputError as exc:                           # один плохой файл не мешает проверить остальные
                errors.append(str(exc))
                report.problems.append(unread(path, "Файл не прочитан", str(exc)))
                continue
            text = "\n".join(line.text for line in contract.lines)
            if text in texts:
                report.notes.append(f"«{path.name}» повторяет «{texts[text]}», проверен один раз.")
                continue
            texts[text] = path.name
            if not contract.is_contract:
                report.problems.append(unread(path, "Файл не похож на договор",
                                              "В начале нет слов «договор», «контракт», «соглашение» или «меморандум»."))
                continue
            if contract.kazakh_only:
                report.notes.append(f"«{path.name}» на казахском: проверены числа, пустые места и условия, а даты словами "
                                    "агент не разбирает. Сроки посмотрите сами.")
            report.checked.append(check(contract, conditions, ctx))
        if not report.checked:
            raise InputError(" ".join(errors) or "Среди файлов нет договоров: в начале документа должно быть слово "
                                                 "«Договор», «Контракт» или «Соглашение».")
        return report.result(ctx.out_dir)


def unread(path: Path, title: str, why: str) -> Finding:
    return Finding("low", f"Проверить человеку: {title.lower()}", why, f"Файл «{path.name}» в проверку не вошёл", path.name,
                   "Загрузить договор с текстом в формате DOCX", OWNER)


def read_conditions(path: Path) -> list[rules.Condition]:
    result = []
    for row in read_table(path, CONDITIONS):
        title, signs = to_text(row["title"]), rules.parse_signs(to_text(row["signs"]))
        where = f"Список условий «{path.name}», строка {row[ROW]}"
        if not title or not signs:
            raise InputError(f"{where}: нужны название условия и признаки в тексте через запятую.")
        kinds = {norm(x) for x in to_text(row["kinds"]).split(",") if x.strip()} - {"все"}
        if unknown := kinds - set(_KINDS):
            raise InputError(f"{where}: неизвестный вид договора «{', '.join(sorted(unknown))}». "
                             f"Можно: все, {', '.join(_KINDS)}.")
        level = _LEVELS.get(norm(row["severity"]))
        if level is None:
            raise InputError(f"{where}: важность «{row['severity']}» непонятна. Можно: высокая, средняя, низкая.")
        result.append(rules.Condition(title, signs, frozenset(kinds), level,
                                      to_text(row["fix"]) or f"Добавить условие «{title}»",
                                      to_text(row["basis"]) or "must_have"))
    return result


def check(c: Contract, conditions: list[rules.Condition], ctx: Context) -> Checked:
    tolerance, limit = ctx.norms.number("sum_tolerance"), ctx.norms.number("prepay_limit")
    blanks, blank_status, later = rules.check_blanks(c)
    dates, date_status, events = rules.check_dates(c)
    answers = {rules.WORDS: rules.check_words(c), rules.SPEC: rules.check_spec(c, tolerance),
               rules.BLANKS: (blanks, blank_status), rules.DATES: (dates, date_status),
               rules.PREPAY: rules.check_prepay(c, limit), rules.PARTIES: rules.check_parties(c),
               rules.TERMS: rules.check_terms(c, conditions)}
    if not c.kind:
        answers[rules.TERMS] = answers[rules.TERMS][0], "вид не определён, только общие"
    unique = {(r.title, r.quote): r for remarks, _ in answers.values() for r in remarks}       # объединённые ячейки
    return Checked(c, list(unique.values()), events, {name: status for name, (_, status) in answers.items()}, later)


AGENT = ContractCheck()
