"""Выписки из приказов: проверить приказ и дать каждому получателю только его строку."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from kuam_core.contract import Agent, Column, Context, InputError, InputSpec, Manifest, Param, Result
from kuam_core.tables import norm, read_table, to_text

from . import demo, report, rules
from .extracts import Template
from .parse import read_order
from .rules import BY_GROUP, BY_UNIT, PERSON, Issue, Units

UNITS = (
    Column("group", "Группа", ("группа или программа", "группы", "шифр группы", "код группы", "учебная группа",
                               "академическая группа", "топ", "тобы", "топ шифры", "образовательная программа", "программа", "оп", "код программы",
                               "білім беру бағдарламасы")),
    Column("unit", "Подразделение", ("получатель", "деканат", "факультет", "высшая школа", "деканат получатель",
                                     "подразделение получатель", "кому направить", "куда направить", "бөлімше",
                                     "құрылымдық бөлімше", "алушы", "жоғары мектеп")),
    Column("program", "Программа", ("образовательная программа", "оп", "код программы", "специальность",
                                    "білім беру бағдарламасы"), required=False))
MODES = {**dict.fromkeys(("человек", "на человека", "студент", "сотрудник", "адам", "адамға"), PERSON),
         **dict.fromkeys(("группа", "группу", "на группу", "топ", "топқа"), BY_GROUP),
         **dict.fromkeys(("подразделение", "на подразделение", "деканат", "факультет", "бөлімше", "бөлімшеге"), BY_UNIT)}


class OrderExtracts(Agent):
    manifest = Manifest(
        key="order_extracts", order=15, name_ru="Выписки из приказов", name_kk="Бұйрықтардан үзінді көшірмелер",
        tagline="Проверяет приказ и готовит выписки: каждому только его строка, номер и дата",
        problem="Один приказ касается многих студентов или сотрудников, а подразделению или человеку нужна из него "
                "только своя строка. Когда выписки набирают вручную, номер, дату и ФИО приходится переносить и сверять для каждого получателя.",
        owner="Канцелярия и офис регистратора", trigger="Когда приказ подписан и зарегистрирован",
        steps=("Читает приказы на русском и казахском: номер, дату, основание, подпись, пункты и списки людей",
               "Проверяет реквизиты и сверяет число людей в тексте со списком",
               "Ищет повторы, пустые графы и противоположные действия в разных приказах",
               "Находит получателя по справочнику групп",
               "Откладывает строки, по которым приказ нужно уточнить, и объясняет почему",
               "Готовит выписки, реестр выдачи и письма"),
        outputs=("Пакет выписок, DOCX: каждая с новой страницы", "Реестр выписок и отложенных строк, XLSX",
                 "Сводка с закрытыми ФИО, DOCX", "Письма исполнителям приказов и подразделениям"),
        ai_role="Не используется. Номер, дату и строку агент переносит из приказа дословно, без пересказа.",
        human_decision="Сотрудник сверяет выписку с подлинником, подписывает, ставит печать и выдаёт. "
                       "Приказ исправляет только его исполнитель.",
        analog="Костанайский региональный университет имени Ахмет Байтұрсынұлы: «Формирование "
               "выписок из приказов»",
        analog_url="https://ksu.edu.kz/ru/ai-sana/",
        analog_result="По странице вуза, сервис формирует выписки из приказов о переводе и грантах, им пользуется Офис"
                      " регистратора. Измеренный эффект не опубликован.",
        inputs=(InputSpec("orders", "Приказы", "Каждый приказ отдельным файлом: шапка с номером и датой, «ПРИКАЗЫВАЮ» или "
                          "«БҰЙЫРАМЫН», пункты и люди таблицей или списком. Можно несколько файлов", (".docx",), multiple=True),
                InputSpec("units", "Справочник групп", "Группа или программа и подразделение, куда отдать выписку",
                          (".xlsx", ".csv"), required=False, columns=UNITS),
                InputSpec("template", "Шаблон выписки", "Документ Word с полями {номер}, {дата}, {фио}, {пункт}, {строка}. "
                          "Без него выписка идёт во встроенном виде", (".docx",), required=False)),
        params=(Param("by", "На кого делать выписки", PERSON, "человек, группа или подразделение"),),
        data="personal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return {"orders": demo.orders(folder), "units": [demo.units(folder)]}

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        if (by := MODES.get(norm(params["by"]))) is None:
            raise InputError("«На кого делать выписки»: напишите «человек», «группа» или «подразделение», "
                             f"а указано «{params['by']}».")
        norms = ctx.norms
        stop, days = rules.stop_words(norms.text("stop")), int(norms.number("conflict_days"))
        template = Template(inputs["template"][0]) if inputs.get("template") else None
        units = read_units(inputs["units"][0]) if inputs.get("units") else None
        orders, issues = rules.check_versions([read_order(path) for path in inputs["orders"]])
        if not any(order.people for order in orders):
            raise InputError("В приказах не найдено ни одного человека. Нужна таблица с графой «ФИО» или список, где строка "
                             "начинается с фамилии и имени.")
        for order in orders:
            issues += rules.check_order(order, ctx.today, norms.ref("requisites"))
        issues += rules.check_units(orders, units, by, inputs["units"][0].name if units else "")
        window = f"{norms.ref('conflict_days')}: сравниваются приказы в пределах {days} дней"
        issues += rules.check_conflicts(orders, days, window)
        for issue in issues:
            issue.stop = issue.kind == "annex" or rules.KINDS[issue.kind][1] in stop          # без действия выписки не бывает
        held = {id(p) for issue in issues if issue.stop for p in issue.people}
        extracts = rules.pack(orders, held, units, by)
        issues += privacy(extracts)
        return report.build(orders, issues, extracts, held, norms, template, by, ctx.out_dir)


def read_units(path: Path) -> Units:
    units = Units()
    for row in read_table(path, UNITS, merged_numbers=True):
        unit = to_text(row["unit"])
        for key in ("group", "program"):
            if (value := to_text(row[key])) and unit:
                units.add(value, unit)
    if not units.items:
        raise InputError(f"В справочнике «{path.name}» нет ни одной строки, где заполнены и группа, и подразделение.")
    return units


def privacy(extracts: list[rules.Extract]) -> list[Issue]:
    """Приказ, у которого часть текста не вошла в выписку: там названы другие люди."""
    issues = {}
    for extract in extracts:
        order = extract.order
        texts = (("основание", order.basis or extract.people[0].point.basis), ("заголовок", order.heading),
                 ("вводная часть", order.preamble))
        parts = [title for title, text in texts if rules.strangers(text, extract.people, order.people)]
        if parts and id(order) not in issues:
            issues[id(order)] = Issue("privacy", order, "В выписках этот текст заменён словами «указано в приказе» или "
                                      "пропущен, чтобы получатель не увидел чужих ФИО",
                                      f"ФИО есть здесь: {', '.join(parts)}", "текст приказа", "Ничего исправлять не нужно, проверьте вид выписки")
    return list(issues.values())


AGENT = OrderExtracts()
