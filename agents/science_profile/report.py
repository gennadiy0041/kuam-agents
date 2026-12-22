"""Сборка результата: таблицы, замечания, черновики и файлы."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from kuam_core.contract import Bar, Chart, Context, Draft, Finding, Metric, Result, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.tables import plural, to_text

from . import rules
from .exports import Problem
from .rules import CHECK, FIX, OK, OPENALEX, PENDING, PUBLISHER, STATES, Fix, Match, OrgName, Person, Record, Work

SHOWN = 20                                  # строк таблицы на экране; полностью — в файлах
SHOWN_REQUESTS, SHOWN_QUESTIONS = 6, 4      # замечаний каждого вида на экране
MAX_DRAFTS, MAX_BASES = 6, 3
SHOWN_ROWS = 6                              # номеров строк из одного файла в источнике замечания
LISTED = 25                                 # работ в тексте одного обращения: базе хватает примеров
QUOTED = 200                                # знаков строки аффилиации в замечании: бывает целая биография
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
OWNER = "Департамент науки"
STATE_COLUMNS = ("Работ", "Привязаны верно", "Исправить в базе", "Вуза нет в статье", "Остальные")
TONES = {OK: "good", FIX: "bad", PUBLISHER: "warn", CHECK: "warn", PENDING: "warn"}
GUIDES = {"OpenAlex": "request_openalex", "Scopus": "request_scopus", "Web of Science": "request_wos"}
LANGUAGES = {"kk": "казахский", "ru": "русский", "en": "английский", "": "не указан"}
MEMO = {
    "kk": ("Қазақша", "Мақалада университет атауын дәл осылай жазыңыз:",
           "Атауды қысқартпаңыз және өз бетіңізше аудармаңыз. Атаудан кейін қала мен елді көрсетіңіз. "
           "Мақаланы жібермес бұрын ORCID нөміріңізді енгізіңіз."),
    "ru": ("Русский", "В статье пишите название университета точно так:",
           "Не сокращайте название и не переводите его сами. После названия укажите город и страну. "
           "Перед отправкой статьи впишите свой номер ORCID."),
    "en": ("English", "Write the university name in your paper exactly as follows:",
           "Do not abbreviate or translate the name yourself. Add the city and the country after the name. "
           "Give your ORCID iD when you submit the paper."),
}


@dataclass
class Request:
    """Одно обращение в базу: у всех работ одна и та же строка аффилиации."""
    base: str
    text: str
    items: list[tuple[Work, Fix]]

    @property
    def now(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(o for _, f in self.items for o in f.now))

    @property
    def title(self) -> str:
        shown = {f.now for _, f in self.items}
        where = "не привязаны к вузу" if len(shown) > 1 or len(self.now) > 1 else \
            f"у организации «{self.now[0]}»" if self.now else "без организации"
        return f"{self.base}: {_count(self.items)} {where}"

    @property
    def works(self) -> list[Work]:
        return [w for w, _ in self.items]


@dataclass
class Report:
    ctx: Context
    works: list[Work]
    names: list[OrgName]
    people: list[Person]
    answers: list[dict]
    problems: list[Problem]
    records: int
    skipped: int
    has_registry: bool
    missing: list[Work]                     # есть в базе, нет в реестре вуза
    absent: list[Record]                    # есть в реестре, не найдены в выгрузках
    first_seen: dict[tuple[str, str], dt.date]

    def __post_init__(self):
        self.states = Counter(w.state for w in self.works)
        self.asked: list[tuple[Work, Match]] = [(w, m) for w in self.works for m in w.asked]
        self.counts = rules.spellings(self.works, self.names)
        self.chosen = {code: rules.preferred(self.counts, code) for code in MEMO}
        self.target = (self.chosen["en"] or self.names[0]).text
        self.requests = self._requests([(w, f) for w in self.works for f in w.fixes])

    @staticmethod
    def _requests(items: list[tuple[Work, Fix]]) -> list[Request]:
        groups = defaultdict(list)
        for work, fix in items:
            groups[(fix.record.base, fix.text)].append((work, fix))
        requests = [Request(base, text, group) for (base, text), group in groups.items()]
        return sorted(requests, key=lambda r: -len(r.items))

    def is_new(self, work: Work, fix: Fix) -> bool:
        return self.first_seen[(fix.record.base, work.id)] >= self.ctx.today

    def guide(self, base: str) -> str:
        return self.ctx.norms.text(GUIDES.get(base, "request_other"))

    def build(self) -> Result:
        total, wrong, right = len(self.works), self.states[FIX], self.states[OK]
        records = [r for w in self.works for r in w.records]
        checked = any(r.orgs is not None for r in records) and any(s for r in records for s in r.raw)
        new = sum(self.is_new(w, f) for r in self.requests for w, f in r.items)
        if wrong:
            result = (f"В {wrong} из них вуз указан в статье, но в базе стоит другая организация или пусто. Чтобы это "
                      f"исправить, хватит {plural(len(self.requests), 'обращения', 'обращений', 'обращений')}.")
        elif checked:
            result = "Работ, которые нужно исправить в базе, не найдено."
        elif self.works:
            result = "Привязка к вузу не проверена: в выгрузках нет строки аффилиации или организации из базы."
        else:
            result = "Все записи в выгрузках раньше выбранного года начала."
        screen = (self.request_table(), self.question_table(), self.registry_diff(), self.year_table(),
                  self.department_table(), self.problem_table())
        return Result(
            summary=f"Работ без повторов — {total}. {result}",
            metrics=[
                Metric("Работ без повторов", str(total), f"записей {self.records}, повторов {self.records - total}"),
                Metric("Исправить в базе", str(wrong), f"новых заявок {new}" if checked else "не проверялось",
                       "bad" if wrong else "good" if checked else "neutral"),
                Metric("Привязаны верно", str(right), f"из {total}" if checked else "не проверялось",
                       "good" if right else "warn" if checked else "neutral"),
                Metric("Вопросов авторам", str(len(self.asked)),
                       "совпало только имя" if self.people else "список авторов не загружен",
                       "warn" if self.asked else "good" if self.people else "neutral")],
            charts=[Chart("Работы по состоянию привязки", [
                Bar(state, count, str(count), TONES.get(state, "neutral")) for state in STATES
                if (count := self.states[state])], max(self.states.values()))] if self.works else [],
            findings=self.findings(), tables=[_short(t) for t in screen if t.rows], drafts=self.drafts(),
            files=self.files(), notes=self.notes(new))

    # ---------- таблицы ----------
    def request_table(self) -> Table:
        rows = [[w.title, w.year or "—", r.base, f.text, "; ".join(f.now) or "не указана", f.record.link or "—",
                 "новая" if self.is_new(w, f) else f"готовилась {self.first_seen[(r.base, w.id)]:%d.%m.%Y}",
                 w.first("doi") or "—", f.record.place, f.text_place] for r in self.requests for w, f in r.items]
        return Table("Заявки на исправление", ["Работа", "Год", "База", "Строка аффилиации из статьи", "Сейчас в базе",
                                               "Ссылка", "Заявка", "DOI", "Запись в выгрузке", "Откуда строка"], rows,
                     f"Во всех заявках нужная организация — «{self.target}»")

    def question_table(self) -> Table:
        return Table("Подтвердить у авторов", ["Работа", "Год", "Как записан в базе", "Кого спросить", "Почему", "Где"],
                     [[w.title, w.year or "—", m.seen, m.person.name, m.why, w.places] for w, m in self.asked],
                     "До ответа автора работа не засчитывается кафедре")

    def registry_diff(self) -> Table:
        rows = [["есть в базе, нет в реестре", w.title, w.year or "—", w.first("doi") or "—", w.places]
                for w in self.missing]
        rows += [["есть в реестре, нет в выгрузках", r.title, r.year or "—", r.doi or "—", r.place]
                 for r in self.absent]
        return Table("Сверка с внутренним реестром", ["Расхождение", "Работа", "Год", "DOI", "Где"], rows)

    def _states_row(self, name: str, works: list[Work]) -> list:
        states = Counter(w.state for w in works)
        shown = [states[s] for s in (OK, FIX, PUBLISHER)]
        return [name, len(works), *shown, len(works) - sum(shown)]

    def year_table(self) -> Table:
        years = sorted({w.year for w in self.works}, key=lambda y: -(y or 0))
        rows = [self._states_row(str(y or "не указан"), [w for w in self.works if w.year == y]) for y in years]
        return Table("По годам", ["Год", *STATE_COLUMNS], rows)

    def department_table(self) -> Table:
        minimum = int(self.ctx.norms.number("min_authors")) if self.people else 0
        rows = [[name, "не показано", "—", "—", "—", "—"] if works is None else self._states_row(name, works)
                for name, works in rules.by_departments(self.works, self.people, minimum).items()]
        return Table("По кафедрам", ["Кафедра", *STATE_COLUMNS], rows,
                     "По алфавиту. Учтены только подтверждённые авторы. Общая работа двух кафедр учтена у обеих")

    def problem_table(self) -> Table:
        return Table("Строки, которые нужно уточнить", ["Где", "Что в строке", "Что не так"],
                     [[p.place, p.value or "пусто", p.what] for p in self.problems])

    def full_registry(self) -> Table:
        rows = [[w.id, w.title, w.year or "—", "; ".join(name for name, _ in w.records[0].names), w.first("journal"),
                 w.first("issn"), w.first("kind"), _unique(r.base for r in w.records), w.state, w.reason,
                 _unique(s for r in w.records for s in r.raw), _unique(o for r in w.records for o in r.orgs or []),
                 _unique(sorted(m.person.department for m in w.matches if m.sure)), w.link, w.places]
                for w in self.works]
        return Table("Реестр", ["ID или DOI", "Название", "Год", "Авторы", "Журнал", "ISSN", "Тип", "Источник",
                                "Состояние", "Почему", "Строка аффилиации из статьи", "Организация в базе", "Кафедра",
                                "Ссылка", "Где в файлах"], rows, "Порядок: по годам и названиям")

    def answer_table(self) -> Table:
        """Прошлые ответы вместе с новыми вопросами: хранить нужно только последний файл."""
        rows = [[to_text(a[k]) for k in ("work", "code", "name", "title")]
                + ["", "ответ получен раньше", "моя" if a["mine"] else "не моя", a["when"] or to_text(a["date"])]
                for a in self.answers]
        rows += [[w.id, m.person.code, m.person.name, w.title, m.seen, m.why, "", ""] for w, m in self.asked]
        return Table("Ответы авторов", ["ID или DOI", "Код автора", "Автор", "Работа", "Как записан в базе",
                                        "Почему спрашиваем", "Решение", "Дата"], rows,
                     "В колонке «Решение» напишите «моя» или «не моя» и загрузите файл при следующем запуске")

    def spelling_table(self) -> Table:
        return Table("Написания названия", ["Написание", "Язык", "Статус", "Работ"], [
            [n.text, LANGUAGES[n.language],
             "официальное" if n.official else "действующее" if n.active else "прежнее", count]
            for n, count in self.counts.items()])

    # ---------- замечания ----------
    def findings(self) -> list[Finding]:
        found = []
        ours = [r for r in self.requests if r.base == OPENALEX]
        if ours and not self.states[OK]:
            found.append(Finding(
                "high", "Ни одна работа не привязана к вузу",
                "Возможно, у вуза нет своей записи в базе или в ней стоит название, которого нет в списке. "
                "OpenAlex берёт организации из реестра ROR: пока записи нет, привязывать работы не к чему.",
                f"вуз указан в статьях, но не в базе: {self.states[FIX]}; привязаны верно: 0",
                _places(ours[0].works[0].records),
                "Сначала найти вуз на ror.org. Если записи нет, подать заявку: curation-request.ror.org. Условие: "
                f"{self.ctx.norms.text('request_ror')}.", OWNER))
        for r in self.requests[:SHOWN_REQUESTS]:
            empty = ["пусто"] if any(not f.now for _, f in r.items) else []
            now = [f"«{o}»" for o in r.now[:5]] + [f"ещё {len(r.now) - 5}"] * (len(r.now) > 5) + empty
            text = r.text if len(r.text) <= QUOTED else r.text[:QUOTED] + "…"
            found.append(Finding(
                "medium", r.title, "В статьях вуз указан, а база его не показывает.",
                f"строка из статьи: «{text}»; в базе: {', '.join(now)}; "
                f"пример: {r.items[0][1].record.link or r.works[0].title}",
                _places(x for w in r.works for x in w.records),
                f"Проверить и подать одно обращение: {self.guide(r.base)}.", OWNER))
        for work, match in self.asked[:SHOWN_QUESTIONS]:
            found.append(Finding("medium", f"Нужен ответ автора: {match.person.name}",
                                 f"«{work.title}», {work.year or 'год не указан'}",
                                 f"в базе: «{match.seen}»; {match.why}", _places(work.records),
                                 "Спросить автора, его ли это работа. До ответа она не засчитана.", OWNER))
        if self.states[PUBLISHER]:
            found.append(self._finding(
                "low", self._with(PUBLISHER), "вуз не указан в самой статье",
                "Заявка в базу не поможет: ошибки базы здесь нет.",
                "Если автор тогда работал в вузе, он может написать в журнал. Данные, связанные с DOI, исправляет "
                + self.ctx.norms.text("request_publisher") + "."))
        if self.states[CHECK]:
            found.append(self._finding(
                "low", self._with(CHECK), "проверить вручную", "Точного ответа по правилам нет.",
                "Открыть статью. Если это вуз, добавить написание в список названий и запустить агента снова. "
                "Если база привязала чужую работу, попросить её убрать."))
        if self.missing:
            found.append(Finding("low", f"{_count(self.missing)}: нет во внутреннем реестре",
                                 "Работа есть в базе и относится к вузу, а в реестре не нашлась ни по DOI, "
                                 "ни по названию.", _titles(self.missing),
                                 _places(r for w in self.missing for r in w.records),
                                 "Проверить и внести в реестр.", OWNER))
        if self.absent:
            found.append(Finding("low", f"{_count(self.absent)} из реестра: нет в выгрузках",
                                 "Работа есть в реестре вуза, но не встретилась ни в одном файле.",
                                 _titles(self.absent), _places(self.absent),
                                 "Проверить DOI: по названию на другом языке работу не найти. "
                                 "Возможно, журнал не входит в эти базы.", OWNER))
        if groups := rules.same_titles(self.works):
            examples = "; ".join(f"«{g[0].title}»: {', '.join(w.first('doi') or 'без DOI' for w in g)}"
                                 for g in groups[:3])
            found.append(Finding("low", f"Одинаковые названия у разных записей: {len(groups)}",
                                 "Это может быть препринт и статья, повтор или работы с одним названием.",
                                 examples + (f" и ещё {len(groups) - 3}" if len(groups) > 3 else ""),
                                 _places(r for g in groups for w in g for r in w.records),
                                 "Решить, одна это работа или разные. Агент считает их отдельно.", OWNER))
        return found

    def _with(self, state: str) -> list[Work]:
        return [w for w in self.works if w.state == state]

    @staticmethod
    def _finding(severity: str, works: list[Work], title: str, detail: str, action: str) -> Finding:
        groups = defaultdict(list)
        for work in works:
            groups[work.reason].append(work)
        evidence = "; ".join(f"{_titles(group, 3 if len(groups) == 1 else 1)} — {reason}"
                             for reason, group in list(groups.items())[:3])
        evidence += "; остальные — в файле «Реестр публикаций.xlsx»" if len(groups) > 3 else ""
        return Finding(severity, f"{_count(works)}: {title}", detail, evidence,
                       _places(r for w in works for r in w.records), action, OWNER)

    # ---------- черновики ----------
    def letter(self, request: Request, items: list[tuple[Work, Fix]]) -> str:
        works = "\n".join(f.record.link or w.title for w, f in items[:LISTED])
        works += f"\nand {len(items) - LISTED} more works with the same string" if len(items) > LISTED else ""
        return (f"Affiliation string in the papers: \"{request.text}\"\n"
                f"Institution shown now: {'; '.join(request.now) or 'none'}\n"
                f"Correct institution: {self.target}\nWorks:\n{works}")

    def drafts(self) -> list[Draft]:
        drafts = []
        for base in dict.fromkeys(r.base for r in self.requests):
            fresh = [(r, items) for r in self.requests if r.base == base
                     and (items := [(w, f) for w, f in r.items if self.is_new(w, f)])]
            if fresh and len(drafts) < MAX_BASES:
                count = _count([item for _, items in fresh for item in items])
                letters = "\n\n".join(f"{i}. {self.letter(r, items)}" for i, (r, items) in enumerate(fresh, start=1))
                drafts.append(Draft(
                    "document", f"Исправление привязки в базе {base}: {count}",
                    f"Как подать: {self.guide(base)}.\nОбращений: {len(fresh)}, по одному на строку аффилиации. "
                    f"Тексты на английском языке.\n\n{EMAIL.sub('[e-mail]', letters)}",
                    f"Поддержка базы {base}", "В статьях указан вуз, а в базе его нет. Точная строка аффилиации и "
                    "ссылка по каждой работе — в файле «Заявки на исправление.xlsx»"))
        unapproved = [LANGUAGES[code] for code, name in self.chosen.items() if not (name and name.official)]
        if unapproved:
            drafts.append(Draft("document", "Утвердить единое написание названия вуза",
                                "\n\n".join("\n".join([title, *lines]) for title, lines in self.memo()), OWNER,
                                f"В списке нет официального написания, язык: {', '.join(unapproved)}. В работах "
                                f"встретилось разных написаний: {sum(n > 0 for n in self.counts.values())}"))
        return drafts + self.messages(MAX_DRAFTS - len(drafts))

    def messages(self, room: int) -> list[Draft]:
        by_author: dict[str, list[tuple[Work, Match]]] = defaultdict(list)
        for work, match in self.asked:
            by_author[match.person.code].append((work, match))
        title = "Просьба подтвердить публикации"
        if len(by_author) > room:
            return [Draft("message", title, _question("Список — в файле «Ответы авторов.xlsx»."),
                          "Авторы из файла «Ответы авторов.xlsx»", "У этих работ совпало только имя автора")]
        drafts = []
        for code, pairs in by_author.items():
            lines = [f"— {w.title}, {w.year or 'год не указан'}. {w.link}".strip() for w, _ in pairs[:10]]
            lines += ["Остальные — в файле «Ответы авторов.xlsx»."] if len(pairs) > 10 else []
            drafts.append(Draft("message", title, _question("\n".join(lines)),
                                f"Автор с кодом {code}, имя — в файле «Ответы авторов.xlsx»",
                                f"Совпало только имя автора: {_places(r for w, _ in pairs for r in w.records)}"))
        return drafts

    def memo(self) -> list[tuple[str, list[str]]]:
        sections = []
        for code, (title, lead, rule) in MEMO.items():
            name = self.chosen[code]
            if name is None:
                sections.append((title, ["Написания на этом языке в списке нет. Его должен утвердить вуз."]))
            else:
                sections.append((title, [lead, name.text, rule] + (
                    [] if name.official else ["Это предложение: вуз ещё не утвердил написание на этом языке."])))
        return sections

    # ---------- файлы и оговорки ----------
    def files(self) -> list[Path]:
        out, today = self.ctx.out_dir, f"{self.ctx.today:%d.%m.%Y}"
        extra = [t for t in (self.year_table(), self.department_table(), self.registry_diff(), self.spelling_table(),
                             self.problem_table()) if t.rows]
        files = [save_xlsx(out / "Реестр публикаций.xlsx", [self.full_registry(), *extra], f"Публикации на {today}")]
        if self.requests:
            texts = Table("Тексты для формы", ["База", "Текст обращения"],
                          [[r.base, self.letter(r, r.items)] for r in self.requests], "Одна строка — одно обращение")
            files.append(save_xlsx(out / "Заявки на исправление.xlsx", [self.request_table(), texts]))
            files.append(save_docx(out / "Заявки на исправление.docx", "Заявки на исправление привязки к вузу",
                                   [self._docx_section(i, r) for i, r in enumerate(self.requests, start=1)],
                                   f"Черновик от {today}. Проверяет и отправляет {OWNER}."))
        if self.answers or self.asked:
            files.append(save_xlsx(out / "Ответы авторов.xlsx", [self.answer_table()]))
        files.append(save_docx(out / "Памятка о названии вуза.docx", "Как писать название вуза в статьях", self.memo(),
                               f"Составлено {today} по списку написаний. Официальное написание утверждает вуз."))
        return files

    def _docx_section(self, number: int, request: Request) -> tuple[str, list]:
        more = [f"Показаны первые {LISTED}, все работы — в файле «Заявки на исправление.xlsx»."]
        return (f"{number}. {request.base}, {_count(request.items)}", [
            f"Строка из статьи: «{request.text}»",
            f"Сейчас в базе: {', '.join(f'«{o}»' for o in request.now) or 'организация не указана'}",
            f"Нужно: «{self.target}»", f"Как подать: {self.guide(request.base)}.",
            Table("", ["Работа", "Год", "Ссылка"],
                  [[w.title, w.year or "—", f.record.link or "—"] for w, f in request.items[:LISTED]]),
            *(more if len(request.items) > LISTED else [])])

    def notes(self, new: int) -> list[str]:
        notes = []
        if any(r.base == OPENALEX for r in self.requests):
            notes.append(f"Исправление в OpenAlex действует {self.ctx.norms.text('openalex_scope')}, "
                         "поэтому на одну строку нужно одно обращение.")
        if self.requests and not new:
            notes.append("Новых заявок нет. Подготовленные раньше остаются в файле, пока база не обновится.")
        if len({r.base for r in self.requests}) > MAX_BASES:
            notes.append(f"Черновики готовятся не больше чем для {MAX_BASES} баз. Заявки в остальные — в файлах.")
        records = [r for w in self.works for r in w.records]
        if empty := sorted({r.base for r in records} - {r.base for r in records if any(r.raw)}):
            notes.append(f"В выгрузке {', '.join(empty)} нет строк аффилиации из статей, привязка не проверена. "
                         "Добавьте эту колонку при выгрузке; в OpenAlex она называется raw affiliation strings.")
        blind = sorted({r.base for r in records if r.orgs is None})
        if blind:
            notes.append(f"В выгрузке {', '.join(blind)} нет организации, за которой работа числится в базе. "
                         "Верна ли привязка там, агент не проверил.")
        if not self.people:
            notes.append("Список авторов не загружен: поиск авторов, вопросы к ним и сводка по кафедрам не выполнены.")
        if not self.has_registry:
            notes.append("Внутренний реестр не загружен: сверка с ним не выполнена.")
        if self.skipped:
            notes.append(f"Записей раньше выбранного года: {self.skipped}. Они не вошли в результат.")
        for size, shown, what in ((len(self.requests), SHOWN_REQUESTS, "обращения"),
                                  (len(self.asked), SHOWN_QUESTIONS, "вопросы авторам")):
            if size > shown:
                notes.append(f"В замечаниях первые {what}: {shown} из {size}. Остальные — в таблицах и файлах.")
        return notes + ["Агент ничего не отправляет ни в базы, ни авторам. Журналы и авторов он не оценивает."]


def _count(items: list) -> str:
    return plural(len(items), "работа", "работы", "работ")


def _titles(items: list, shown: int = 3) -> str:
    more = f" и ещё {len(items) - shown}" if len(items) > shown else ""
    return ", ".join(f"«{x.title}»" for x in items[:shown]) + more


def _unique(values) -> str:
    return " | ".join(dict.fromkeys(v for v in values if v))


def _places(records: Iterable[Record]) -> str:
    """«OpenAlex.csv, строки 2, 5, 9 и ещё 12; Scopus.csv, строка 4»."""
    files: dict[str, list[int]] = defaultdict(list)
    for r in records:
        name, _, row = r.place.rpartition(", строка ")
        files[name].append(int(row))
    texts = []
    for name, rows in files.items():
        more = f" и ещё {len(rows) - SHOWN_ROWS}" if len(rows) > SHOWN_ROWS else ""
        texts.append(f"{name}, {'строки' if len(rows) > 1 else 'строка'} "
                     + ", ".join(map(str, sorted(rows)[:SHOWN_ROWS])) + more)
    return "; ".join(texts)


def _short(table: Table) -> Table:
    """Для экрана — первые строки и до семи колонок."""
    note = table.note
    if len(table.rows) > SHOWN:
        note = f"Показаны первые {SHOWN} из {len(table.rows)}, полностью — в файле. {note}".strip()
    return Table(table.title, table.columns[:7], [row[:7] for row in table.rows[:SHOWN]], note)


def _question(body: str) -> str:
    return ("Сәлеметсіз бе! Төменде ғылыми базадағы Сіздікі болуы мүмкін жұмыстар берілген. "
            "Әрқайсысына «менікі» немесе «менікі емес» деп жауап беріңіз.\n\n"
            "Здравствуйте! Ниже работы из научной базы, которые могут быть вашими. "
            f"По каждой ответьте «моя» или «не моя».\n\n{body}")
