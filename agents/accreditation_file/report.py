"""Сборка результата: замечания, досье по стандартам, список «что собрать» и поручения."""

from __future__ import annotations

from pathlib import Path

from kuam_core.contract import SEVERITIES, Bar, Chart, Draft, Finding, Metric, Result, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.norms import Norms
from kuam_core.tables import norm, plural

from .rules import (DONE, EARLY, EMPTY, FUTURE, IS_PLAN, NO_DATE, NO_FILE, NO_KIND, NO_TEXT, OLD, PARTLY, READY, SHARED,
                    STATES, UNCLEAR, Doc, Link, Rec, Rules, by_standard, crowded, needed, number_key,
                    repeated_numbers)

QUALITY, NO_OWNER = "Отдел качества", "Подразделение не указано"
FINDINGS, DRAFTS, SCREEN_ROWS = 20, 6, 40
TONE = {READY: "good", PARTLY: "warn", EMPTY: "bad"}
DOSSIER, COLLECT, TASKS = "Досье по стандартам.docx", "Что собрать к визиту.xlsx", "Поручения подразделениям.docx"
WORDS = ("рекомендация", "рекомендации", "рекомендаций")
# Главная причина → важность и заголовок замечания для рекомендации со статусом «выполнено»
REASONS = {
    IS_PLAN: ("high", "отмечена выполненной, документа о результате в перечне нет"),
    EARLY: ("high", "документ датирован раньше самой рекомендации"),
    FUTURE: ("medium", "дата документа ещё не наступила"),
    NO_FILE: ("medium", "не хватает самого файла"),
    OLD: ("medium", "подтверждение устареет к визиту"),
    NO_DATE: ("low", "у документа нет понятной даты, проверить человеку"),
    NO_KIND: ("low", "вид документа не распознан, проверить человеку"),
    SHARED: ("low", "неясно, к какой рекомендации относится документ, проверить человеку"),
}


def recs_count(n: int) -> str:
    return plural(n, *WORDS)


def of_recs(n: int) -> str:
    """После «из» и «у»: 1 рекомендации, 24 рекомендаций."""
    return plural(n, WORDS[1], WORDS[2], WORDS[2])


def cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def clip(text: str, size: int = 160) -> str:
    return text if len(text) <= size else text[:size].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


def described(link: Link) -> str:
    notes = "; ".join(link.issues.values())
    return link.doc.label + (f" — {notes}" if notes else "")


class Report:
    def __init__(self, rules: Rules, norms: Norms, max_recs: int):
        self.rules, self.norms, self.max_recs = rules, norms, max_recs
        self.recs: list[Rec] = []
        self.docs: list[Doc] = []
        self.orphans: list[tuple[Doc, str]] = []          # документ и номер, которого нет в перечне
        self.unread: list[tuple[str, str, str]] = []      # откуда, что написано, почему не разобрано
        self.blank: list[int] = []
        self.extra: list[str] = []
        self.dated: list[str] = []                        # номера, которые Excel превратил в даты
        self.carried: list[int] = []                      # строки, где стандарт взят из строки выше
        self.files = self.repeats = 0
        self.rec_file = self.doc_file = ""

    # ---------- отбор ----------
    def of(self, state: str, recs: list[Rec] | None = None) -> list[Rec]:
        return [r for r in (self.recs if recs is None else recs) if r.state == state]

    @property
    def claimed(self) -> list[Rec]:
        """Отмечены выполненными, а документов для этого не хватает."""
        return [r for r in self.recs if r.status == DONE and r.state != READY]

    def overdue(self, rec: Rec) -> bool:
        return rec.status != DONE and rec.state != READY and rec.due is not None and rec.due < self.rules.today

    def tight(self, rec: Rec) -> bool:
        return (rec.status != DONE and rec.state != READY and rec.due is not None and not self.overdue(rec)
                and rec.due > self.rules.collect_by)

    def to_collect(self) -> list[Rec]:
        """Сначала то, что уже отмечено выполненным или просрочено."""
        rest = [r for r in self.recs if r.state != READY]
        return sorted(rest, key=lambda r: (not (r.status == DONE or self.overdue(r)), r.state != EMPTY))

    def result(self, out: Path) -> Result:
        findings = sorted(self._findings(), key=lambda f: SEVERITIES.index(f.severity))
        summary, tasks = self._summary(), self._tasks()
        files = [self._dossier(out / DOSSIER), save_xlsx(out / COLLECT, self._sheets(findings), "Что собрать к визиту экспертов")]
        if tasks:
            files.append(self._tasks_file(out / TASKS, tasks))
        return Result(summary=summary, metrics=self._metrics(), findings=findings[:FINDINGS], charts=self._charts(),
                      tables=self._tables(), drafts=tasks[:DRAFTS], files=files,
                      notes=self._notes(len(findings), len(tasks)))

    # ---------- экран ----------
    def _summary(self) -> str:
        ready, partly, empty = (len(self.of(s)) for s in STATES)
        text = (f"К визиту {self.rules.visit:%d.%m.%Y} документами подтверждено {ready} из {of_recs(len(self.recs))}")
        text += (f", ещё {partly} — частично" if partly else "") + (f", без документа — {empty}" if empty else "") + "."
        if self.claimed:
            text += f" Отмечены выполненными, но документов не хватает: {len(self.claimed)}."
        late = sum(self.overdue(r) for r in self.recs)
        return text + (f" Срок уже прошёл: {late}." if late else "")

    def _metrics(self) -> list[Metric]:
        ready, partly, empty = (len(self.of(s)) for s in STATES)
        days = (self.rules.visit - self.rules.today).days
        return [Metric("Подтверждено", str(ready), f"из {len(self.recs)}, до визита {plural(days, 'день', 'дня', 'дней')}",
                       "good" if ready == len(self.recs) else "neutral"),
                Metric("Подтверждено частично", str(partly), "документ есть, но его недостаточно", "warn" if partly else "good"),
                Metric("Нет документа", str(empty), "в перечне нет ни одной строки", "bad" if empty else "good"),
                Metric("Выполнено, но не подтверждено", str(len(self.claimed)), "статус есть, документов не хватает",
                       "warn" if self.claimed else "good")]

    def _charts(self) -> list[Chart]:
        total = len(self.recs)
        states = [Bar(cap(s), len(self.of(s)), str(len(self.of(s))), TONE[s]) for s in STATES]
        shares = []
        for name, recs in by_standard(self.recs).items():
            ready = len(self.of(READY, recs))
            shares.append(Bar(clip(name, 60), 100 * ready / len(recs), f"{ready} из {len(recs)}",
                              "good" if ready == len(recs) else "warn"))
        return [Chart("Готовность рекомендаций", states, total),
                Chart("Подтверждено по стандартам", shares, 100, "Доля рекомендаций с документом о результате")]

    def _tables(self) -> list[Table]:
        tables = [self._standards()]
        if rows := self._collect_rows():
            more = f". Показаны первые {SCREEN_ROWS}, все {len(rows)} — в файле" if len(rows) > SCREEN_ROWS else ""
            tables.append(Table("Что собрать к визиту", self.COLLECT_COLUMNS[:-1], [r[:-1] for r in rows[:SCREEN_ROWS]],
                                f"Собрать до {self._deadline()}{more}"))
        if rows := self._doubtful():
            tables.append(Table("Строки, которые агент не разобрал", ["Откуда", "Что написано", "Почему"],
                                rows[:SCREEN_ROWS], "Проверьте вручную: в подсчёте они не учтены"))
        return tables

    def _standards(self) -> Table:
        rows = [[name, len(recs), *(len(self.of(s, recs)) for s in STATES)] for name, recs in by_standard(self.recs).items()]
        rows.append(["Всего", len(self.recs), *(len(self.of(s)) for s in STATES)])
        return Table("Готовность по стандартам", ["Стандарт", "Рекомендаций", "Подтверждено", "Частично", "Нет документа"],
                     rows)

    COLLECT_COLUMNS = ["Рекомендация", "Стандарт", "Текст", "Подразделение", "Статус", "Готовность", "Что собрать",
                       "Что есть сейчас", "Откуда"]

    def _collect_rows(self) -> list[list]:
        return [[r.number or "без номера", r.standard, r.text, r.owner or NO_OWNER, r.status_text or "не указан", r.state,
                 cap(needed(r, self.rules)), "; ".join(map(described, r.links)) or "—", self._place(r)]
                for r in self.to_collect()]

    def _doubtful(self) -> list[list[str]]:
        rows = [[f"{self.doc_file}, строка {doc.row}", doc.label,
                 self._why_lost(key)]
                for doc, key in self.orphans]
        return rows + [list(row) for row in self.unread]

    @staticmethod
    def _why_lost(key: str) -> str:
        if not key:
            return "не указан номер рекомендации"
        return f"рекомендации {key} нет в перечне" if len(key) <= 20 else f"нет такой рекомендации: «{clip(key, 60)}»"

    def _place(self, rec: Rec) -> str:
        rows = ", ".join(map(str, [rec.row, *rec.more_rows]))
        return f"{self.rec_file}, {'строки' if rec.more_rows else 'строка'} {rows}"

    def _deadline(self) -> str:
        """Крайний день сбора. Если он уже прошёл, честнее сказать «в ближайшие дни»."""
        day = self.rules.collect_by
        return f"{day:%d.%m.%Y}" if day >= self.rules.today else f"{self.rules.visit:%d.%m.%Y}, чем раньше, тем лучше"

    # ---------- замечания ----------
    def _findings(self) -> list[Finding]:
        found = []
        for rec in self.recs:
            found += self._about(rec)
        for doc, recs in crowded(self.recs, self.max_recs):
            found.append(Finding(
                "medium", f"Один документ закрывает {recs_count(len(recs))}", f"{doc.label}. Эксперты могут попросить "
                "отдельное подтверждение по каждой рекомендации.", "Рекомендации: " + ", ".join(
                    r.number or f"строка {r.row}" for r in recs)
                + f". Без вопросов — не больше {self.max_recs} ({self.norms.ref('max_recs')})",
                f"{self.doc_file}, строка {doc.row}",
                "Проверить, что в документе есть раздел по каждой рекомендации, или добавить отдельные документы", QUALITY))
        nameless = [doc for doc, key in self.orphans if not key]
        found += [self._orphan(doc, key) for doc, key in self.orphans if key or len(nameless) <= 3]
        if len(nameless) > 3:
            found.append(Finding(
                "medium", f"Не указан номер рекомендации у документов: {len(nameless)}",
                "Эти документы не отнесены ни к одной рекомендации и в подсчёт не вошли.",
                "; ".join(f"{doc.label} (строка {doc.row})" for doc in nameless[:10])
                + (f" и ещё {len(nameless) - 10}" if len(nameless) > 10 else ""), self.doc_file,
                "Вписать номер рекомендации в каждой строке перечня документов", QUALITY))
        for recs in repeated_numbers(self.recs).values():
            if len({norm(r.standard) for r in recs}) == len(recs) and not any(SHARED in x.issues for r in recs
                                                                             for x in r.links):
                continue                                  # в каждом стандарте своя нумерация, и документы разошлись верно
            found.append(Finding(
                "medium", f"Номер {recs[0].number} есть у нескольких рекомендаций",
                "Документы с этим номером нельзя уверенно отнести к одной из них. Excel показывает 1.10 как 1.1, если "
                "ячейка числовая.", "; ".join(f"строка {r.row}: «{clip(r.text, 80)}»" for r in recs[:10])
                + (f" и ещё {len(recs) - 10}" if len(recs) > 10 else ""), self._place(recs[0]),
                "Дать рекомендациям разные номера или добавить в перечень документов графу «Стандарт»", QUALITY))
        return found + self._small()

    def _about(self, rec: Rec) -> list[Finding]:
        """Главное о рекомендации — одно замечание, чтобы одно и то же не повторялось разными словами."""
        docs = "; ".join(f"{described(x)} (строка {x.doc.row})" for x in rec.links) or "в перечне нет ни одной строки"
        status = f"Статус «{rec.status_text or 'не указан'}»"
        due = f", срок {rec.due_label}" if rec.due else ""
        detail, evidence, place, owner = clip(rec.text), f"{status}{due}. Документы: {docs}", self._place(rec), rec.owner
        if rec.links:
            place += f"; {self.doc_file}"
        verb = "Уточнить" if rec.links and rec.closest.main in (NO_DATE, NO_KIND) else "Собрать"
        need = needed(rec, self.rules)
        action = cap(need) if need.startswith("уточнить") else f"{verb}: {need}"

        def about(severity: str, title: str, what: str) -> Finding:
            return Finding(severity, f"{rec.label}: {title}", detail, evidence, place, what, owner or QUALITY)

        if rec.state == READY:
            wrong = [x for x in rec.links if x.issues.keys() & {EARLY, FUTURE}]
            found = [about("low", "в перечне есть документ с неподходящей датой",
                           "Проверить дату или убрать лишний документ: рекомендация подтверждена другим")] if wrong else []
            if rec.status not in (DONE, UNCLEAR):
                found.append(about("low", f"документ о результате есть, а статус «{rec.status_text}»",
                                   "Проверить, выполнена ли рекомендация полностью, и обновить статус"))
            return found
        if rec.status == DONE:
            severity, title = REASONS[rec.closest.main] if rec.links else ("high", "отмечена выполненной, документа в перечне нет")
            return [about(severity, title, action)]
        if self.overdue(rec):
            days = plural((self.rules.today - rec.due).days, "день", "дня", "дней")
            return [about("high", f"срок прошёл {days} назад", f"Уточнить новый срок до визита. {action}")]
        if self.tight(rec):
            when = "после визита" if rec.due > self.rules.visit else "перед самым визитом"
            sooner = (f"Согласовать срок не позже {self.rules.collect_by:%d.%m.%Y}"
                      if self.rules.collect_by >= self.rules.today else "Уточнить, что можно показать экспертам к визиту")
            return [about("medium", f"срок наступает {when}", f"{sooner}. {action}")]
        return []

    def _orphan(self, doc: Doc, key: str) -> Finding:
        title = (f"Рекомендации {key} нет в перечне" if len(key) <= 20 else
                 f"Не найдена рекомендация «{clip(key, 60)}»") if key else "У документа не указан номер рекомендации"
        detail = "Документ не отнесён ни к одной рекомендации и в подсчёт не вошёл."
        if key.count(".") == 2 and len(key) == 10:
            detail += " Номер похож на дату: Excel мог превратить 1.2 в 01.02."
        elif "." in key and key.endswith("0") and any(number_key(r.number) == key[:-1] for r in self.recs):
            detail += " Возможно, в перечне рекомендаций Excel показывает этот номер без нуля на конце."
        return Finding("medium", title, detail, doc.label, f"{self.doc_file}, строка {doc.row}",
                       "Исправить номер в перечне документов" if key else "Вписать номер рекомендации", QUALITY)

    def _small(self) -> list[Finding]:
        """Мелочи одним замечанием на вид, чтобы не заслоняли главное."""
        def group(items: list, title: str, evidence, source: str, action: str) -> list[Finding]:
            if not items:
                return []
            shown = "; ".join(map(evidence, items[:10])) + (f" и ещё {len(items) - 10}" if len(items) > 10 else "")
            return [Finding("low", f"{title}: {len(items)}", "Агент не угадывает, проверить человеку.", shown, source,
                            action, QUALITY)]

        def row(rec: Rec) -> str:
            return f"строка {rec.row}"

        proofs = [x.doc for r in self.recs for x in r.links if not x.issues and not x.doc.place]
        proofs = list(dict.fromkeys(proofs))
        return [
            *group([r for r in self.recs if r.status == UNCLEAR], "Статус не указан или непонятен",
                   lambda r: f"{r.label}: «{r.status_text}»", self.rec_file, "Написать: выполнено, в работе, не начато"),
            *group([r for r in self.recs if not r.due and r.status != DONE and r.state != READY], "Срок без точной даты",
                   lambda r: f"{r.label}: «{r.due_text}»", self.rec_file,
                   "Если срок есть, записать его датой ДД.ММ.ГГГГ: без даты агент сроки не проверяет"),
            *group([r for r in self.recs if not r.number], "Рекомендации без номера", row, self.rec_file,
                   "Дать номер: по нему подбираются документы"),
            *group([r for r in self.recs if r.text == NO_TEXT], "Нет текста рекомендации", row, self.rec_file,
                   "Вписать текст рекомендации"),
            *group([r for r in self.recs if not r.owner], "Подразделение не указано", row, self.rec_file,
                   "Назначить ответственное подразделение"),
            *group(proofs, "Не указано, где лежит документ", lambda d: f"{d.label} (строка {d.row})", self.doc_file,
                   "Записать папку, номер дела или имя файла"),
            *group(self.extra, "Файла нет в перечне документов", str, "Сами документы",
                   "Добавить строку в перечень или убрать лишний файл"),
        ]

    # ---------- файлы ----------
    def _dossier(self, path: Path) -> Path:
        r, ready = self.rules, len(self.of(READY))
        sections: list[tuple[str, list]] = [
            ("", [f"Визит экспертов: {r.visit:%d.%m.%Y}. Состояние на {r.today:%d.%m.%Y}.",
                  f"Рекомендаций: {len(self.recs)}. Подтверждено документами: {ready}, подтверждено частично: "
                  f"{len(self.of(PARTLY))}, без документа: {len(self.of(EMPTY))}.",
                  "Проект. Перед показом экспертам досье читает и утверждает отдел качества."]),
            ("Сводка по стандартам", [self._standards()])]
        for name, recs in by_standard(self.recs).items():
            rows = [[rec.number or "—", self._what(rec), rec.done_text or f"Статус: {rec.status_text or 'не указан'}",
                     self._proofs(rec),
                     self._readiness(rec)] for rec in recs]
            sections.append((name, [Table(name, ["№", "Рекомендация", "Что сделано", "Чем подтверждено",
                                                 "Готовность и что дополнить"], rows)]))
        sections.append(("Как определена готовность", [
            "Подтверждено: есть документ о результате (отчёт, протокол, акт, справка, снимок страницы), он составлен "
            f"не раньше рекомендации и не раньше {r.fresh_from:%d.%m.%Y}.",
            "Подтверждено частично: документ есть, но это только план или приказ, либо к его дате, виду или файлу "
            "есть вопрос.",
            "Нет документа: в перечне нет ни одного документа по рекомендации.",
            "Положения, политики, правила и учебные планы действуют до отмены, поэтому их возраст не проверяется."]))
        return save_docx(path, "Досье по рекомендациям внешних экспертов", sections,
                         "Собрано по перечням отдела качества. Содержание документов проверяет человек.")

    @staticmethod
    def _what(rec: Rec) -> str:
        due = rec.due_label or "не указан"
        return f"{rec.text}\nОтвечает: {rec.owner or 'не указано'}. Срок: {due}"

    @staticmethod
    def _proofs(rec: Rec) -> str:
        """У подтверждённой рекомендации оговорки к остальным документам эксперту не нужны: они есть в таблице XLSX."""
        links = sorted(rec.links, key=lambda x: bool(x.issues))
        return "\n".join((x.doc.label if rec.state == READY else described(x))
                         + (f". Где: {x.doc.place}" if x.doc.place else "") for x in links) or "—"

    def _readiness(self, rec: Rec) -> str:
        return cap(rec.state) + ("" if rec.state == READY else f".\nДополнить: {needed(rec, self.rules)}")

    def _sheets(self, findings: list[Finding]) -> list[Table]:
        links = {}
        for rec in self.recs:
            for link in rec.links:
                links.setdefault(id(link.doc), []).append((rec, link))
        lost: dict[int, list[str]] = {}
        for doc, key in self.orphans:
            lost.setdefault(id(doc), []).append(self._why_lost(key))
        many = {id(doc): f"один документ на {recs_count(len(recs))}" for doc, recs in crowded(self.recs, self.max_recs)}
        documents = []
        for doc in self.docs:
            pairs = links.get(id(doc), [])
            notes = [f"{rec.label}: {'; '.join(x.issues.values())}" for rec, x in pairs if x.issues]
            notes += [many[id(doc)]] if id(doc) in many else []
            notes += lost.get(id(doc), [] if pairs else ["повтор строки"])
            documents.append([doc.row, ", ".join(rec.number or f"строка {rec.row}" for rec, _ in pairs) or "—", doc.title,
                              doc.kind_text or "—", doc.date or doc.date_text or "—", doc.number or "—", doc.place or "—",
                              "; ".join(notes) or "вопросов нет"])
        sheets = [Table("Что собрать", self.COLLECT_COLUMNS, self._collect_rows(), f"Собрать до {self._deadline()}"),
                  Table("Все рекомендации", ["Рекомендация", "Стандарт", "Текст", "Подразделение", "Срок", "Статус",
                                             "Готовность", "Документов"],
                        [[r.number or "без номера", r.standard, r.text, r.owner or NO_OWNER, r.due or r.due_text or "—",
                          r.status_text or "не указан", r.state, len(r.links)] for r in self.recs]),
                  Table("Документы", ["Строка", "Рекомендации", "Документ", "Вид", "Дата", "Номер", "Где лежит",
                                      "Что проверить"], documents)]
        if rows := self._doubtful():
            sheets.append(Table("Не разобрано", ["Откуда", "Что написано", "Почему"], rows))
        if len(findings) > FINDINGS:
            sheets.append(Table("Замечания", ["Замечание", "О чём", "На чём основано", "Откуда", "Что сделать", "Кому"],
                                [[f.title, f.detail, f.evidence, f.source, f.action, f.owner] for f in findings],
                                "Сначала важные. На экране показаны первые " + str(FINDINGS)))
        return sheets

    # ---------- поручения ----------
    def _tasks(self) -> list[Draft]:
        groups: dict[str, list[Rec]] = {}
        for rec in self.to_collect():
            groups.setdefault(norm(rec.owner), []).append(rec)
        return [self._task(recs) for recs in groups.values()]

    def _task(self, recs: list[Rec]) -> Draft:
        owner = recs[0].owner or NO_OWNER
        own = norm(owner) == norm(QUALITY)                 # отделу качества не нужно передавать документы самому себе
        lines = [f"{n}. Рекомендация {r.number or 'без номера'}: «{clip(r.text, 220)}»\n   Нужно: {self._ask(r)}."
                 for n, r in enumerate(recs, start=1)]
        body = "\n".join([
            f"{self.rules.visit:%d.%m.%Y} ожидается визит внешних экспертов. Отдел качества собирает подтверждения "
            "по рекомендациям прошлых проверок.",
            f"{'Нужно собрать' if own else 'Просим передать в отдел качества'} до {self._deadline()}:", *lines,
            "К каждому документу укажите дату, номер и место хранения." + (
                "" if own else " Если документ уже передан или рекомендация отнесена к вам ошибочно, сообщите об этом.")])
        return Draft("task", f"Документы к визиту экспертов: {recs_count(len(recs))}", body, owner,
                     f"Готовность на {self.rules.today:%d.%m.%Y}: " + "; ".join(f"{r.label} — {r.state}" for r in recs)
                     + f". Последующий контроль рекомендаций: {self.norms.ref('followup')}")

    def _ask(self, rec: Rec) -> str:
        text = needed(rec, self.rules)
        if self.overdue(rec):
            text += f"; срок {rec.due_label} прошёл, сообщите новый"
        elif self.tight(rec):
            near = "наступит после визита" if rec.due > self.rules.visit else "наступит перед самым визитом"
            text += f"; срок {rec.due_label} {near}, предложите более ранний"
        return text

    def _tasks_file(self, path: Path, tasks: list[Draft]) -> Path:
        return save_docx(path, "Поручения подразделениям (черновики)",
                         [(task.addressee, task.body.split("\n")) for task in tasks],
                         "Черновики. Отдел качества проверяет их и рассылает сам.")

    # ---------- оговорки ----------
    @staticmethod
    def _some(items: list, limit: int = 20) -> str:
        more = f" и ещё {len(items) - limit}" if len(items) > limit else ""
        return ", ".join(map(str, items[:limit])) + more

    def _notes(self, findings: int, tasks: int) -> list[str]:
        notes = ["Готовность определена по перечню документов: вид, дата, номер. Содержание документов агент не читает.",
                 f"Условия и сроки аккредитации записаны {self.norms.text('contract')} "
                 f"({self.norms.get('contract').source}): "
                 "сверьте с ним дату визита и требования к отчёту."]
        if unknown := [r for r in self.recs if not r.issued]:
            notes.append(f"У {of_recs(len(unknown))} нет даты, поэтому не проверено, не составлен ли документ раньше рекомендации. "
                         "Добавьте графу «Дата рекомендации» или укажите дату отчёта экспертов.")
        if self.files:
            notes.append(f"Загружено файлов: {self.files}. Проверено только, что файл из перечня есть среди них.")
        else:
            notes.append("Сами документы не загружены: есть ли файлы на месте, агент не проверял.")
        if self.orphans:
            notes.append(f"Документы, которые не удалось отнести к рекомендации: {len(self.orphans)}. Когда номера исправят, "
                         "готовность может вырасти.")
        if united := [r for r in self.recs if r.more_rows]:
            notes.append(f"Рекомендации, записанные в нескольких строках, посчитаны один раз: "
                         f"{self._some([r.number for r in united])}. Выполненной такая рекомендация считается, "
                         "когда выполнены все строки.")
        if self.dated:
            notes.append(f"Excel превратил номера рекомендаций в даты. Агент прочитал их обратно, проверьте: "
                         f"{self._some(self.dated)}.")
        if self.carried:
            notes.append(f"Стандарт не указан и взят из строки выше: {self.rec_file}, строки {self._some(self.carried)}.")
        if self.repeats:
            notes.append(f"Повторы строк в перечне документов: {self.repeats}. Учтены один раз.")
        if self.blank:
            notes.append(f"Строки перечня документов, где документ ещё не вписан: {self._some(self.blank)}.")
        if findings > FINDINGS:
            notes.append(f"Показаны {FINDINGS} замечаний из {findings}, все — в файле «{COLLECT}», лист «Замечания».")
        if tasks > DRAFTS:
            notes.append(f"Здесь {DRAFTS} поручений из {tasks}, все — в файле «{TASKS}».")
        return notes
