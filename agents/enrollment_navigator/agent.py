"""Навигатор зачисления: показывает, какой шаг не закрыт у заявки, и готовит сообщение на двух языках."""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from kuam_core.contract import (Agent, Bar, Chart, Context, Draft, Finding, InputError, InputSpec, Manifest, Metric,
                                Param, Result, Table)
from kuam_core.export import save_docx, save_xlsx
from kuam_core.norms import Norms
from kuam_core.tables import money, plural, to_decimal

from . import demo, reading, rules
from .rules import Case, Limits, Step

HERE = Path(__file__).resolve().parent
TABLES = (".xlsx", ".csv")
SHOWN = 5                               # примеров в замечании; полный список — в файле
MAX_DRAFTS = 6
MAX_COLUMNS = 7                         # более широкую таблицу на экране не прочитать, она остаётся в файле
OPERATOR = "Оператор call-центра"
ADMISSION = "Приёмная комиссия"
REWRITE = {
    "type": "object", "additionalProperties": False, "required": ["texts"],
    "properties": {"texts": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "text"],
        "properties": {"id": {"type": "string"}, "text": {"type": "string"}}}}},
}
REWRITE_TASK = (
    "Сделай каждое сообщение для поступающего короче и понятнее. Пиши на языке из поля language, вежливо, "
    "простыми словами. Поля в фигурных и квадратных скобках, числа и название документа сохрани без изменений. "
    "Не добавляй обещаний, сроков и условий, которых нет в тексте. Верни id и новый text для каждого сообщения."
)


class EnrollmentNavigator(Agent):
    manifest = Manifest(
        key="enrollment_navigator", order=6, name_ru="Навигатор зачисления", name_kk="Оқуға қабылдау навигаторы",
        tagline="Показывает, какой шаг не закрыт у заявки, и готовит сообщение на двух языках",
        problem="Между заявкой и зачислением несколько шагов: документы, договор, оплата. Сведения о них лежат "
                "в разных выгрузках, и оператору трудно увидеть, кому помочь сегодня, пока срок не прошёл.",
        owner="Call-центр и приёмная комиссия",
        trigger="Каждый рабочий день, когда в папку кладут свежие выгрузки",
        steps=("Проверяет файлы: повторы ID, шаги без заявки, даты в будущем, незнакомые этапы",
               "Убирает зачисленных, отказавшихся и тех, кто просил не писать",
               "Находит первый незакрытый обязательный шаг, срок и число дней ожидания",
               "Сверяется с журналом касаний, чтобы не писать слишком часто и о закрытом шаге",
               "Составляет список на день по сроку и дням ожидания, подставляет шаг и срок в утверждённый текст",
               "Считает воронку и справочную сумму по незавершённым заявкам"),
        outputs=("Список «Кому помочь сегодня», XLSX", "Воронка по этапам и программам",
                 "Черновики сообщений на казахском и русском", "Сводка для руководства, DOCX",
                 "Список строк, которые нужно исправить в выгрузке"),
        ai_role="Не обязателен. Предлагает более короткий вариант типового текста на двух языках. Видит только шаблон "
                "и название шага, заявок не видит. Сроки и суммы вставляет код.",
        human_decision="Оператор проверяет и отправляет сообщение сам, решает, звонить или нет. "
                       "Решение о приёме принимает вуз по своим правилам.",
        analog="Университет штата Джорджия (США): помощник поступающих Pounce",
        analog_url="https://www.brookings.edu/articles/"
                   "freezing-summer-melt-in-its-tracks-increasing-college-enrollment-with-ai/",
        analog_result="Эксперимент со случайным отбором: среди тех, кто выбрал этот вуз, доля начавших учёбу "
                      "выше на 3,3 процентного пункта.",
        inputs=(
            InputSpec("applications", "Заявки", "Выгрузка из amoCRM, Platonus или другой системы, одна строка — одна "
                      "заявка. ФИО, ИИН и телефоны удалите: нужен только ID",
                      TABLES, columns=reading.APPLICATIONS),
            InputSpec("steps", "Выполненные шаги", "Какие документы сданы, подписан ли договор, есть ли оплата. "
                      "«Да» или «нет», пусто — «нет»", TABLES, columns=reading.MARKS),
            InputSpec("contacts", "Журнал касаний", "Кому и когда уже писали или звонили. Без него агент не знает, "
                      "кто просил не писать", TABLES, required=False, columns=reading.CONTACTS),
            InputSpec("checklist", "Свой список шагов", "Заменяет встроенный: шаги, сроки и тексты сообщений",
                      TABLES, required=False, columns=reading.CHECKLIST),
            InputSpec("words", "Свой словарь названий", "Заменяет встроенный: как в выгрузке называются этапы, статусы "
                      "и языки", TABLES, required=False, columns=reading.WORDS),
        ),
        params=(Param("price", "Стоимость года обучения, ₸", "",
                      "Для справочной суммы по незавершённым заявкам. Пусто — не считать"),
                Param("limit", "Сколько заявок в списке на день", "30", "Столько, сколько операторы успеют обработать",
                      "number", 1, 1000)),
        data="personal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder, HERE / "steps.csv")

    def demo_params(self) -> dict[str, str]:
        return {"price": "600 000"}

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        price, problems = read_price(params["price"]), []
        words = reading.Words(_file(inputs, "words") or HERE / "words.csv")
        checklist = _file(inputs, "checklist") or HERE / "steps.csv"
        steps = reading.read_checklist(checklist, words)
        levels = {level for s in steps if s.required for level in s.levels}
        apps = reading.read_applications(inputs["applications"][0], words, ctx.today, problems, levels)
        marks = reading.read_marks(inputs["steps"][0], words, ctx.today, problems, apps, steps)
        contacts = _file(inputs, "contacts")
        touches = reading.read_contacts(contacts, words, ctx.today, problems, apps, steps) if contacts else {}
        limits = read_limits(ctx.norms, {a.level for a in apps.values()})
        cases = [rules.examine(a, steps, marks.get(a.id, []), touches.get(a.id, []), limits, ctx.today)
                 for a in apps.values()]
        report = Report(ctx, cases, problems, steps, limits, words.values("этап"), price, int(float(params["limit"])),
                        inputs["applications"][0].name, checklist.name, bool(touches),
                        sum(1 for c in cases if not c.group and c.app.id not in marks))
        return report.result()


def _file(inputs: dict[str, list[Path]], key: str) -> Path | None:
    return (inputs.get(key) or [None])[0]


def read_price(text: str) -> Decimal | None:
    if not text:
        return None
    price = to_decimal(text)
    if price is None or price <= 0:
        raise InputError(f"«Стоимость года обучения»: нужно число больше нуля, а указано «{text}».")
    return price


def read_limits(norms: Norms, levels: set[str]) -> Limits:
    gap, reminders, soon, stale = (int(norms.number(k)) for k in
                                   ("contact_gap_days", "max_reminders", "soon_days", "stale_days"))
    ends = {level: tuple(rules.day_month(part) for part in norms.text(key).split(","))
            for level, key in rules.LEVELS.items() if level in levels}
    return Limits(gap, reminders, soon, stale, ends)


@dataclass
class Report:
    """Собирает экран и файлы из проверенных заявок."""
    ctx: Context
    cases: list[Case]
    problems: list[reading.Problem]
    steps: list[Step]
    limits: Limits
    stages: list[str]
    price: Decimal | None
    size: int
    source: str
    checklist: str
    has_contacts: bool                  # в журнале есть касания этих заявок
    unmarked: int                       # незавершённые заявки, которых нет в файле шагов

    def __post_init__(self) -> None:
        self.active = [c for c in self.cases if not c.group]
        self.queue = rules.day_list(self.cases)
        self.listed = self.queue[:self.size]
        self.groups = rules.messages(self.listed)
        self.by_stage, self.excluded = rules.funnel(self.cases, self.stages)
        blocked = Counter(c.step.name for c in self.active if c.step)
        self.blocked = [(name, blocked[name]) for name in dict.fromkeys(s.name for s in self.steps) if blocked[name]]
        self.total = self.price * len(self.active) if self.price is not None else None

    def result(self) -> Result:
        findings, today, problems, programs = self.findings(), self.today_table(), self.problem_table(), self.programs()
        rewrites = self.rewrites()
        drafts = self.drafts()[:MAX_DRAFTS - len(rewrites)] + rewrites
        tables = [today] + [t for t in (programs, problems) if t.rows and len(t.columns) <= MAX_COLUMNS]
        book = save_xlsx(self.ctx.out_dir / "Список на сегодня.xlsx",
                         [today, self.message_table(), self.all_table(), self.funnel_table(), programs, problems],
                         f"Навигатор зачисления, {self.ctx.today:%d.%m.%Y}")
        return Result(self.summary(), self.metrics(), findings, self.charts(), tables, drafts=drafts,
                      files=[book, self.brief(findings)], notes=self.notes(len(drafts) - len(rewrites)))

    # ---------- главное ----------
    def summary(self) -> str:
        text = f"Незавершённых заявок: {len(self.active)} из {len(self.cases)}. " + (
            f"Сегодня стоит помочь по {plural(len(self.queue), 'заявке', 'заявкам', 'заявкам')}."
            if self.queue else "Список на сегодня пуст.")
        if self.blocked:
            step, count = max(self.blocked, key=lambda pair: pair[1])
            text += f" Чаще всего не закрыт шаг «{step}»: {count} из {len(self.active)}."
        return text

    def metrics(self) -> list[Metric]:
        urgent = sum(c.left <= self.limits.soon for c in self.queue)
        waiting = len(self.queue) - len(self.listed)
        amount = Metric("Справочная сумма", "не посчитана", "укажите стоимость года обучения")
        if self.total is not None:
            amount = Metric("Справочная сумма", money(self.total),
                            f"{len(self.active)} × {money(self.price)} за год, это не прогноз")
        return [Metric("Не завершены", str(len(self.active)), f"из {len(self.cases)} заявок"),
                Metric("В списке на сегодня", str(len(self.listed)),
                       f"ещё в очереди: {waiting}" if waiting else "весь список", "warn" if self.queue else "good"),
                Metric("Срок близко или прошёл", str(urgent), f"из {len(self.queue)} на сегодня: осталось "
                       f"{rules.days(self.limits.soon)} или меньше", "bad" if urgent else "good"), amount]

    def charts(self) -> list[Chart]:
        active = [Bar(name, count, str(count)) for name, count in self.by_stage]
        out = [Bar(name, count, str(count), "good" if name == rules.ENROLLED else "neutral")
               for name, count in self.excluded]
        blocked = [Bar(name, count, str(count), "warn") for name, count in self.blocked]
        if ready := sum(c.state == rules.READY for c in self.active):
            blocked.append(Bar("Все шаги закрыты", ready, str(ready), "good"))
        charts = [Chart("Где сейчас заявки", active + out, _top(active + out),
                        f"В воронке {len(self.active)}, вне её {len(self.cases) - len(self.active)}, "
                        f"всего {len(self.cases)} уникальных ID")]
        return charts + ([Chart("Какой шаг не закрыт первым", blocked, _top(blocked),
                                "Только незавершённые заявки")] if blocked else [])

    # ---------- замечания ----------
    def findings(self) -> list[Finding]:
        limits, queue = self.limits, self.queue
        late = [c for c in queue if c.left < 0]
        soon = [c for c in queue if 0 <= c.left <= limits.soon]
        calls = [c for c in queue if c.action == rules.CALL]
        no_text = [c for c in queue if c.action == rules.NO_TEXT]
        ready = [c for c in self.active if c.state == rules.READY]
        stale = sorted((c for c in self.active if c.waited > limits.stale and c.state != rules.READY),
                       key=lambda c: -c.waited)
        past, silent = ([c for c in self.cases if c.group == group] for group in (rules.PAST, rules.SILENT))
        found = [
            self._finding("high", "Срок шага прошёл", late,
                          "Зачисление ещё идёт, но срок, который назначил вуз, закончился.",
                          lambda c: f"«{c.step.name}», {c.deadline:%d.%m.%Y}: {c.why}",
                          "Решить, можно ли принять документ позже, и связаться с поступающим", ADMISSION),
            self._finding("high", "Срок шага близко", soon, f"До срока осталось {rules.days(limits.soon)} или меньше.",
                          lambda c: f"«{c.step.name}», {c.deadline:%d.%m.%Y}: {c.why}",
                          "Начать день с этих заявок: они стоят в начале списка", OPERATOR),
            self._finding("medium", "Лимит напоминаний исчерпан", calls,
                          f"О шаге уже напоминали {plural(limits.reminders, 'раз', 'раза', 'раз')} или больше. "
                          "Новое сообщение не готовится.",
                          lambda c: f"«{c.step.name}», {c.why}", "Решить, звонить ли и чем помочь", OPERATOR),
            self._finding("medium", "Все шаги закрыты, а заявка не завершена", ready,
                          "Обязательные шаги отмечены, статус «зачислен» не стоит.",
                          lambda c: f"этап «{c.app.stage}», ждёт {rules.days(c.waited)}, "
                                    f"зачисление до {c.deadline:%d.%m.%Y}",
                          "Проверить, включена ли заявка в приказ о зачислении", ADMISSION),
            self._finding("medium", f"Нет движения больше {plural(limits.stale, 'дня', 'дней', 'дней')}", stale,
                          "В выгрузках за это время нет ни закрытого шага, ни новой даты этапа.",
                          lambda c: f"«{c.step.name}», {rules.days(c.waited)}",
                          "Уточнить, что мешает: документ, оплата или изменились планы", OPERATOR),
            self._finding("medium", "Нет текста на языке заявки", no_text, "Черновик сообщения не создан.",
                          lambda c: f"шаг «{c.step.name}», язык «{c.app.language or 'не указан'}»",
                          "Добавить текст в список шагов или написать самостоятельно", ADMISSION),
            self._finding("low", "Активные заявки прошлого набора", past,
                          "Зачисление для них закончилось, поэтому в список и сумму они не входят.",
                          lambda c: f"подана {c.app.applied:%d.%m.%Y}, зачисление шло до {c.deadline:%d.%m.%Y}",
                          "Закрыть заявку или перенести в новый набор", ADMISSION),
            self._problem_finding(),
            self._finding("info", "Просили не писать", silent, "Сообщения для них не готовятся.", lambda c: c.why,
                          "Сверить с журналом: если просьбы не было, исправить запись", OPERATOR),
        ]
        return [f for f in found if f]

    def _finding(self, severity, title, cases, detail, value, action, owner) -> Finding | None:
        if not cases:
            return None
        shown = cases[:SHOWN]
        rest = f"; и ещё {len(cases) - SHOWN}" if len(cases) > SHOWN else ""
        return Finding(severity, f"{title}: {plural(len(cases), 'заявка', 'заявки', 'заявок')}", detail,
                       "; ".join(f"{c.app.id}: {value(c)}" for c in shown) + rest,
                       f"«{self.source}», {_rows([c.app.row for c in shown])}; список шагов «{self.checklist}»",
                       action, owner)

    def _problem_finding(self) -> Finding | None:
        if not self.problems:
            return None
        shown, places = self.problems[:SHOWN], []
        rest = f"; и ещё {len(self.problems) - SHOWN}" if len(self.problems) > SHOWN else ""
        for file in dict.fromkeys(p.file for p in shown):
            numbers = list(dict.fromkeys(p.row for p in shown if p.file == file and p.row))
            places.append(f"«{file}»" + (f", {_rows(numbers)}" if numbers else ""))
        count = plural(len(self.problems), "замечание", "замечания", "замечаний")
        return Finding("medium", f"Выгрузку нужно поправить: {count}",
                       "Агент не угадывает значения. Как учтена каждая строка, показано в таблице ниже.",
                       "; ".join(f"{p.id}: {p.what}" if p.id else p.what for p in shown) + rest,
                       "; ".join(places) + rest,
                       "Внести правки в CRM или учебную систему и сделать выгрузку заново", ADMISSION)

    # ---------- таблицы ----------
    def today_table(self) -> Table:
        shown, total = len(self.listed), len(self.queue)
        part = f"Показаны {shown} из {total}" if shown < total else "Весь список"
        note = f"Сначала ближайший срок, затем самое долгое ожидание. {part}"
        return Table("Кому помочь сегодня",
                     ["Заявка", "Не закрыт шаг", "Ждёт, дней", "Срок", "Почему сегодня", "Что сделать", "Язык"],
                     [[c.app.id, c.step.name, c.waited, c.deadline, c.why, c.action, c.app.language or "не указан"]
                      for c in self.listed], note)

    def message_table(self) -> Table:
        return Table("Сообщения", ["Заявка", "Язык", "Шаг", "Текст"],
                     [[c.app.id, c.app.language, c.step.name, c.text] for c in self.listed if c.text],
                     "Вместо [имя] или [есімі] впишите имя и проверьте текст. Агент ничего не отправляет")

    def all_table(self) -> Table:
        columns = ["Заявка", "Строка в выгрузке", "Программа", "Этап", "Не закрыт шаг", "Осталось шагов", "Ждёт, дней",
                   "Срок", "Почему в списке или нет"]
        waiting = {c.app.id for c in self.queue[self.size:]}
        rows = []
        for c in self.cases:
            row = [c.app.id, c.app.row, c.app.program, c.app.stage]
            if c.group:
                row += ["", "", "", "", f"вне воронки: {c.group.lower()}"]
            else:
                row += [c.step.name if c.step else "—", c.open_steps, c.waited, c.deadline,
                        "в очереди" if c.app.id in waiting else c.state]
            rows.append(row)
        return Table("Все заявки", columns, rows)

    def funnel_table(self) -> Table:
        rows = [[name, count] for name, count in self.by_stage] + [["Всего не завершены", len(self.active)]]
        rows += [[name, count] for name, count in self.excluded] + [["Всего уникальных заявок", len(self.cases)]]
        return Table("Воронка", ["Этап", "Заявок"], rows)

    def programs(self) -> Table:
        stages = [name for name, count in self.by_stage if count]
        counts = Counter((c.app.program, c.app.stage) for c in self.active)
        names = sorted({c.app.program for c in self.active})
        rows = [[name, *(counts[name, s] for s in stages), sum(counts[name, s] for s in stages)] for name in names]
        return Table("Заявки по программам", ["Программа", *stages, "Всего"], rows, "Только незавершённые заявки")

    def problem_table(self) -> Table:
        return Table("Что исправить в выгрузке", ["Файл", "Строка", "Заявка", "Что не так", "Как учтено"],
                     [[p.file, p.row or "—", p.id or "—", p.what, p.effect] for p in self.problems])

    # ---------- черновики ----------
    def drafts(self) -> list[Draft]:
        contact = (f"напоминаний об этом шаге меньше {self.limits.reminders}, после касания прошло не меньше "
                   f"{plural(self.limits.gap, 'дня', 'дней', 'дней')}" if self.has_contacts
                   else "касаний в журнале нет, проверьте, не писали ли недавно")
        return [Draft("message", f"{step}, {language}: {plural(len(group), 'заявка', 'заявки', 'заявок')}",
                      group[0].text, ", ".join(c.app.id for c in group),
                      f"шаг «{step}» не закрыт, срок {deadline:%d.%m.%Y}; {contact}")
                for (step, language, deadline), group in sorted(self.groups.items(), key=lambda item: -len(item[1]))]

    def rewrites(self) -> list[Draft]:
        """ИИ видит только шаблоны. Его текст — предложение хозяину списка шагов, в сообщения он не попадает."""
        used, texts = {c.step for group in self.groups.values() for c in group}, {}
        for step in sorted(used, key=lambda s: s.row):
            texts |= {f"{step.row}-{language}": (step.name, language, text)
                      for language, text in step.texts.items() if text}
        if not texts:
            return []
        data = [{"id": key, "step": step, "language": language, "text": text}
                for key, (step, language, text) in texts.items()]
        answer = self.ctx.ai.ask_json("короткие тексты", REWRITE_TASK, json.dumps(data, ensure_ascii=False), REWRITE)
        accepted = {}
        for key, new in _answers(answer):
            step, language, old = texts.get(key, ("", "", ""))
            if rules.safe_rewrite(step, old, new, language):
                accepted[key] = f"Шаг «{step}», {language}\nСейчас: {old}\nКороче: {new.strip()}"
        if not accepted:
            return []
        count = plural(len(accepted), "предложение", "предложения", "предложений")
        return [Draft("document", f"Тексты короче: {count} ИИ",
                      "\n\n".join(accepted.values()), "Сотрудник, который ведёт список шагов",
                      f"ИИ получил {plural(len(texts), 'шаблон', 'шаблона', 'шаблонов')} из «{self.checklist}». "
                      "Поля, числа и название шага сверены с исходным текстом")]

    # ---------- файлы и оговорки ----------
    def brief(self, findings: list[Finding]) -> Path:
        out = _pairs([(name.lower(), count) for name, count in self.excluded]) or "нет"
        steps = sorted(self.blocked, key=lambda pair: -pair[1])[:3]
        amount = "Стоимость года не указана, сумма не посчитана." if self.total is None else (
            f"{len(self.active)} × {money(self.price)} = {money(self.total)}. Это не прогноз: сумма показывает, "
            "сколько стоил бы год обучения, если бы все незавершённые заявки дошли до зачисления.")
        stages = [*self.by_stage, ("Всего", len(self.active))]
        funnel = (Table("", [name for name, _ in stages], [[count for _, count in stages]])
                  if len(stages) <= MAX_COLUMNS else _pairs(stages) + ".")
        return save_docx(self.ctx.out_dir / "Сводка для руководства.docx",
                         f"Навигатор зачисления: сводка на {self.ctx.today:%d.%m.%Y}",
                         [("Коротко", [self.summary()]),
                          ("Незавершённые заявки по этапам", [funnel, f"Вне воронки: {out}."]),
                          ("Какие шаги чаще всего не закрыты", [_pairs(steps) + "." if steps else "Нет."]),
                          ("Справочная сумма", [amount]),
                          ("Что решить", [f"{f.title}. {f.action}." for f in findings if f.severity != "info"]
                           or ["Срочных решений нет."])],
                         "Подготовлено агентом по выгрузке без ФИО и телефонов. Людей агент не оценивает.")

    def notes(self, shown_drafts: int) -> list[str]:
        notes = ["Агент ничего не отправляет: сообщения проверяет и отправляет оператор.",
                 "Если у шага нет своего срока, взят последний день зачисления по Типовым правилам приёма. Для "
                 "иностранных граждан, отслуживших срочную службу, MBA и DBA сроки другие, проверьте их отдельно."]
        if not self.has_contacts:
            notes.insert(0, "Журнал касаний не загружен, или в нём нет записей об этих заявках: агент не знает, кому "
                            "уже писали и кто просил не писать. Проверьте это до отправки.")
        if self.unmarked:
            notes.append(f"В файле шагов не нашлось {plural(self.unmarked, 'заявки', 'заявок', 'заявок')}: "
                         "считаем, что там не закрыт ни один шаг.")
        if len(self.programs().columns) > MAX_COLUMNS:
            notes.append("Таблица по программам широкая, она в файле «Список на сегодня.xlsx».")
        if len(self.groups) > shown_drafts:
            notes.append(f"На экране черновики для {shown_drafts} из {len(self.groups)} видов сообщений. "
                         "Тексты для всех заявок списка — в файле «Список на сегодня.xlsx», лист «Сообщения».")
        return notes


def _answers(answer) -> list[tuple[str, str]]:
    """Локальная модель может нарушить схему, поэтому берём только пары «id — текст»."""
    items = answer.get("texts") if isinstance(answer, dict) else None
    return [(item["id"], item["text"]) for item in (items if isinstance(items, list) else [])
            if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("text"), str)]


def _top(bars: list[Bar]) -> float:
    return max((b.value for b in bars), default=0)


def _pairs(items: list[tuple[str, int]]) -> str:
    return "; ".join(f"{name}\u00a0—\u00a0{count}" for name, count in items)


def _rows(numbers: list[int]) -> str:
    return ("строки " if len(numbers) > 1 else "строка ") + ", ".join(map(str, numbers))


AGENT = EnrollmentNavigator()
