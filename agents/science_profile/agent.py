"""Научный профиль университета: собирает публикации из выгрузок баз и готовит исправления привязки к вузу."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections import defaultdict
from fractions import Fraction
from pathlib import Path

from kuam_core.contract import Agent, Context, InputSpec, Manifest, Param, Result
from kuam_core.tables import to_text

from . import demo, exports, rules
from .report import Report
from .rules import Person, Setup, Work

TABLE = (".csv", ".xlsx")
MAX_AI_STRINGS = 60
AI_RULES = (
    "Ниже известные написания названия университета и пронумерованные строки аффилиации из статей. "
    "Найди строки, где назван этот же университет, но иначе: сокращение, перевод, опечатка. "
    "Верни id строки и quote — дословный кусок строки с названием. Похожие названия других организаций не возвращай.")
AI_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["matches"], "properties": {"matches": {
        "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["id", "quote"],
                                   "properties": {"id": {"type": "integer"}, "quote": {"type": "string"}}}}}}


class ScienceProfile(Agent):
    manifest = Manifest(
        key="science_profile", order=7, name_ru="Научный профиль университета",
        name_kk="Университеттің ғылыми профилі",
        tagline="Собирает публикации из открытых баз и готовит заявки на исправление аффилиации",
        problem="Научные базы привязывают статьи к организациям автоматически и иногда ошибаются: в статье вуз указан, "
                "а в базе работа числится за другой организацией. Такие работы не видны в профиле вуза.",
        owner="Департамент науки",
        trigger="Раз в квартал или перед отчётом, по свежим выгрузкам из баз",
        steps=("Приводит DOI к одному виду и убирает повторы",
               "Находит авторов вуза по ORCID и по имени. Если совпало только имя, спрашивает автора",
               "Сверяет строку аффилиации из статьи с организацией в базе",
               "Готовит заявки на исправление базы. Если вуза нет в самой статье, говорит, что нужен издатель",
               "Сравнивает с внутренним реестром и собирает разные написания названия вуза"),
        outputs=("Реестр публикаций XLSX", "Заявки на исправление XLSX и DOCX", "Список для ответов авторов XLSX",
                 "Памятка о названии вуза на трёх языках DOCX", "Сводка по годам и кафедрам"),
        ai_role="Необязателен. Модель на сервере вуза подсказывает, где в строке аффилиации может стоять необычное "
                "написание вуза. Такие работы попадают в список на проверку, заявок по подсказке агент не готовит.",
        human_decision="Автор подтверждает, что работа его. Заявки проверяет и отправляет Департамент науки. "
                       "Официальное написание названия утверждает вуз.",
        analog="Брауновский университет (США): Researchers@Brown, автор подтверждает публикации из баз",
        analog_url="https://vivo.brown.edu/publications",
        analog_result="Публикации раз в неделю собираются из PubMed и Web of Science, автор принимает запись или "
                      "отмечает «это не моя публикация». Измеренный эффект не опубликован.",
        inputs=(
            InputSpec("publications", "Выгрузки из научных баз",
                      "CSV из OpenAlex или Scopus, таблица Web of Science или Crossref. Можно несколько файлов",
                      TABLE, multiple=True, columns=exports.PUBLICATIONS),
            InputSpec("org_names", "Написания названия вуза", "Все варианты: официальные, прежние, сокращённые", TABLE,
                      columns=exports.ORG_NAMES),
            InputSpec("authors", "Авторы вуза", "Для поиска по ORCID и имени и для сводки по кафедрам", TABLE,
                      required=False, columns=exports.PEOPLE),
            InputSpec("registry", "Внутренний реестр публикаций", "Для сверки: чего нет в реестре и чего нет в базах",
                      TABLE, required=False, columns=exports.REGISTRY),
            InputSpec("decisions", "Ответы авторов", "Файл «Ответы авторов.xlsx» прошлого запуска с решениями", TABLE,
                      required=False, multiple=True, columns=exports.DECISIONS)),
        params=(
            Param("start_year", "Год начала", "2000", "Более ранние работы не войдут", "number", 1950, 2100),
            Param("title_min", "Сходство названий, %", "90", "Для работ без DOI и написаний вуза", "number", 70, 100),
            Param("name_min", "Сходство имён, %", "85", "Чем ниже, тем больше вопросов авторам", "number", 70, 100)),
        data="personal")

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder)

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        problems: list[exports.Problem] = []
        start, title_min, name_min = (Fraction(params[key]) for key in ("start_year", "title_min", "name_min"))
        records = exports.read_publications(inputs["publications"], problems)
        recent = [r for r in records if not r.year or r.year >= start]
        names = exports.read_org_names(inputs["org_names"][0], problems)
        people = exports.read_people(inputs["authors"][0], problems) if inputs.get("authors") else []
        answers = exports.read_decisions(inputs.get("decisions") or [], problems)

        works = rules.merge(recent, title_min, name_min)
        for first, other in rules.doubtful_merges(works):
            problems.append(exports.Problem(other.place, other.title, f"объединена с «{first.title}» ({first.place}), "
                                                                      "но названия различаются. Проверьте"))
        finder, decisions = rules.Finder(people, name_min), defaultdict(list)
        for order, row in enumerate(answers):
            code = to_text(row["code"])
            decisions[rules.work_key(to_text(row["work"]))].append((order, code, row["mine"]))
            if people and code not in finder.people:
                problems.append(exports.Problem(row["place"], code, "код автора не найден в списке, ответ не учтён"))
        for work in works:
            rules.link_people(work, finder, decisions)
        setup = Setup(names, title_min, has_people=bool(people), others=rules.namesakes(works, names))
        setup.guesses = ask_ai(ctx, works, setup, people)
        for work in works:
            rules.judge(work, setup)
        missing, absent = [], []
        if inputs.get("registry"):
            rows = [r for r in exports.read_registry(inputs["registry"][0], problems) if not r.year or r.year >= start]
            missing, absent, shifted = rules.compare(works, rows, title_min)
            for row, work in shifted:
                problems.append(exports.Problem(row.place, row.title, f"год в реестре — {row.year}, в базе — "
                                                                      f"{work.year}. Считается одной работой"))
        return Report(
            ctx=ctx, works=works, names=names, people=people, answers=answers, problems=problems,
            records=len(recent), skipped=len(records) - len(recent), has_registry=bool(inputs.get("registry")),
            missing=missing, absent=absent,
            first_seen=remember(ctx.state_dir / "заявки.json", works, ctx.today)).build()


def ask_ai(ctx: Context, works: list[Work], setup: Setup, people: list[Person]) -> dict[str, str]:
    """Подсказки о необычных написаниях вуза. Имена ядро заменяет метками, поэтому сопоставляют их только правила."""
    strings = list(dict.fromkeys(s for w in works if w.matches for r in w.records for s in r.raw
                                 if s and not rules.find_name(s, setup.names)))[:MAX_AI_STRINGS]
    if not strings:
        return {}
    data = "Известные написания:\n" + "\n".join(n.text for n in setup.names) + "\n\nСтроки:\n" + \
        "\n".join(f"{i}. {s}" for i, s in enumerate(strings, start=1))
    known = [v for p in people for v in (p.name, p.name_kk, *p.latin)]
    return rules.checked_guesses(ctx.ai.ask_json("affiliations", AI_RULES, data, AI_SCHEMA, names=known), strings)


def remember(path: Path, works: list[Work], today: dt.date) -> dict[tuple[str, str], dt.date]:
    """Когда каждая заявка появилась впервые. В памяти только отпечатки номеров работ, без названий и имён."""
    try:
        seen = {key: dt.date.fromisoformat(day) for key, day in json.loads(path.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, TypeError, AttributeError):        # первый запуск или файл повреждён
        seen = {}
    first = {}
    for base, work in ((f.record.base, w) for w in works for f in w.fixes):
        mark = hashlib.sha256(f"{base}|{work.id}".encode()).hexdigest()[:16]
        first[(base, work.id)] = seen.setdefault(mark, today)
    path.write_text(json.dumps({key: day.isoformat() for key, day in seen.items()}), encoding="utf-8")
    return first


AGENT = ScienceProfile()
