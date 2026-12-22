"""Сторож сайтов: проверка доступности и сертификатов в общей панели агентов.

Проверки, обход страниц и рассылка в Telegram и почту живут в пакете site_watchdog и работают
и без панели: python -m site_watchdog check. Здесь — подключение тех же проверок к панели.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from urllib.parse import urlsplit

from kuam_core.contract import (Agent, Bar, Chart, Column, Context, Draft, Finding, InputError, InputSpec, Manifest,
                                Metric, Param, Result, Table)
from kuam_core.export import save_xlsx
from kuam_core.tables import norm, plural, read_table, to_text

from . import demo
from .site_watchdog.checks import SEVERITY_ORDER, run_checks
from .site_watchdog.config import DEFAULTS, _merge, fmt_local
from .site_watchdog.net import tcp_reachable
from .site_watchdog.state import commit, decide, load_state, save_state

COLUMNS = (
    Column("name", "Название", ("сайт", "сервис", "имя")),
    Column("url", "Адрес", ("url", "ссылка", "адрес сайта")),
    Column("importance", "Важность", ("приоритет",), required=False),
    Column("owner", "Ответственный", ("отдел", "владелец"), required=False),
)
IMPORTANCE = {"": "normal", "высокая": "high", "обычная": "normal", "низкая": "low",
              "high": "high", "normal": "normal", "low": "low"}
SEVERITY = {"critical": "high", "high": "high", "warning": "medium", "notice": "low"}
STATUS = {"critical": "не работает", "high": "серьёзная проблема", "warning": "требует внимания",
          "notice": "есть замечание", "ok": "в порядке"}
EVENT = {"new": "Новая проблема", "escalated": "Стало хуже", "reminder": "Напоминание: не исправлено"}
UNREACHABLE = {"DNS_FAIL", "CONNECT_FAIL"}


class SiteWatchdog(Agent):
    manifest = Manifest(
        key="site_watchdog", order=8, name_ru="Сторож сайтов", name_kk="Сайт күзетшісі",
        tagline="Следит, чтобы сайты и сервисы вуза открывались, и предупреждает до истечения сертификата",
        problem="О сбое сайта или истёкшем сертификате вузы часто узнают от посетителей, а не от своих систем.",
        owner="IT-отдел", trigger="Сам, каждый час по списку адресов",
        steps=("Проверяет DNS, соединение, сертификат, ответ сервера и скорость",
               "Определяет причину и пишет, что именно сделать",
               "Сравнивает с прошлой проверкой: новое, не исправленное, восстановленное",
               "Готовит поручение ответственному, не повторяя его каждый час"),
        outputs=("Состояние всех адресов", "Сроки сертификатов", "Поручения ответственным", "Отчёт XLSX"),
        ai_role="Проверкам не нужен. В недельном обходе страниц ИИ ищет устаревшие и противоречивые тексты.",
        human_decision="IT-отдел решает, что и когда чинить. Агент ничего не меняет на серверах.",
        analog="Гарвардский университет (США): страница состояния систем",
        analog_url="https://status.huit.harvard.edu/",
        analog_result="Открытая страница: какие системы работают, где сбой и какие работы запланированы. "
                      "Измеренный эффект не опубликован.",
        inputs=(InputSpec("targets", "Список адресов", "Название, адрес, важность и ответственный отдел",
                          (".xlsx", ".csv"), columns=COLUMNS),),
        params=(Param("slow", "Медленный ответ, секунд", "6", "Дольше — замечание", "number", 1, 60),),
        data="internal", schedule_hours=1,
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return {"targets": [demo.targets(folder)]}

    def demo_date(self) -> dt.date:
        return demo.NOW.date()

    def run(self, inputs, params, ctx: Context) -> Result:
        targets = read_targets(inputs["targets"][0])
        cfg = _merge(DEFAULTS, {"targets": targets, "slow_threshold_sec": _whole(params["slow"])})
        state_path = ctx.state_dir / "state.json"
        if ctx.demo:
            now, before = demo.NOW, demo.NOW - dt.timedelta(hours=1)
            known = {**cfg, "targets": [t for t in targets if t["name"] in demo.FIXED_SINCE]}
            self._remember(state_path, run_checks(known, before, *demo.network(before)), cfg, before)
            run = run_checks(cfg, now, *demo.network(now))
        else:
            now = dt.datetime.now(dt.timezone.utc)
            run = run_checks(cfg, now)
            if all(any(i["code"] in UNREACHABLE for i in r["issues"]) for r in run["results"]) \
                    and not tcp_reachable(cfg["connectivity_probes"]):
                raise InputError("У сервера с агентом нет связи с интернетом: проверить сайты нельзя. "
                                 "Прошлые результаты сохранены.")
        events, note = self._remember(state_path, run, cfg, now)
        return self._result(run, events, cfg, now, ctx, inputs["targets"][0].name, note)

    @staticmethod
    def _remember(path: Path, run: dict, cfg: dict, now: dt.datetime) -> tuple[list[dict], str | None]:
        state, note = load_state(path)
        events, new_state = decide(state, run, cfg, now)
        save_state(path, commit(new_state, events, now, True))
        return events, note

    def _result(self, run, events, cfg, now, ctx, source, note) -> Result:
        rows = {t["name"]: t["row"] for t in cfg["targets"]}
        by_name = {r["name"]: r for r in run["results"]}
        issues = sorted((i for r in run["results"] for i in r["issues"]), key=lambda i: -SEVERITY_ORDER[i["severity"]])
        findings = [Finding(
            severity=SEVERITY[i["severity"]], title=i["title"], detail=i["details"],
            evidence=_evidence(i, by_name[i["target"]]),
            source=f"{i['url']}, проверка {fmt_local(now, cfg)} ({source}, строка {rows[i['target']]})",
            action=i["hint"], owner=i["owner"]) for i in issues]
        table = Table("Все адреса", ["Сервис", "Адрес", "Состояние", "Сертификат до", "Ответ, с", "Ответственный"],
                      [_row(r, cfg) for r in run["results"]], f"Проверка {fmt_local(now, cfg)}")
        down = sum(r["status"] == "critical" for r in run["results"])
        attention = sum(r["status"] in ("high", "warning") for r in run["results"])
        ok = sum(r["status"] in ("ok", "notice") for r in run["results"])
        resolved = [e["issue"]["title"] for e in events if e["type"] == "resolved"]
        bars = _certificates(run, now)
        total = len(run["results"])
        summary = (f"Проверено {plural(total, 'адрес', 'адреса', 'адресов')}: работает без замечаний {ok}, "
                   f"не работает {down}, требует внимания {attention}.")
        notes = ["Агент только читает: на сайтах и серверах он ничего не меняет.",
                 "Если сертификат не прошёл проверку, страницы этого адреса не запрашиваются."]
        if resolved:
            notes.insert(0, "Восстановлено с прошлой проверки: " + "; ".join(resolved) + ".")
        if note:
            notes.append(note)
        return Result(
            summary=summary,
            metrics=[Metric("Работает", str(ok), f"из {total}", "good" if ok == total else "neutral"),
                     Metric("Не работает", str(down), "критичных", "bad" if down else "good"),
                     Metric("Требует внимания", str(attention), tone="warn" if attention else "good"),
                     Metric("Восстановлено", str(len(resolved)), "с прошлой проверки", "good" if resolved else "neutral")],
            findings=findings, tables=[table], drafts=_tasks(events, now, cfg), notes=notes,
            charts=[Chart("Сколько дней осталось сертификатам", bars, 90, "Предупреждение — за 14 дней")] if bars else [],
            files=[save_xlsx(ctx.out_dir / "Состояние сайтов.xlsx", [
                table, Table("Замечания", ["Важность", "Что случилось", "Подробности", "Что сделать", "Кому"],
                             [[f.severity, f.title, f.detail, f.action, f.owner] for f in findings])],
                "Сайты и сервисы университета")])


def read_targets(path: Path) -> list[dict]:
    targets, names = [], set()
    for row in read_table(path, COLUMNS):
        name, url = to_text(row["name"]), to_text(row["url"])
        where = f"«{path.name}», строка {row['_row']}"
        try:
            parts = urlsplit(url)
            good = parts.scheme in ("http", "https") and bool(parts.hostname) and (parts.port or 1) > 0
        except ValueError:
            good = False
        if not good:
            raise InputError(f"{where}: адрес «{url}» должен начинаться с https:// или http://.")
        importance = IMPORTANCE.get(norm(row["importance"]))
        if importance is None:
            raise InputError(f"{where}: важность «{row['importance']}» — нужно «высокая», «обычная» или «низкая».")
        if not name or name in names:
            raise InputError(f"{where}: название {'пустое' if not name else f'«{name}» повторяется'}. "
                             "У каждого адреса должно быть своё название.")
        names.add(name)
        targets.append({"name": name, "url": url, "importance": importance, "row": row["_row"],
                        "owner": to_text(row["owner"]) or "IT-отдел"})
    return targets


def _whole(text: str) -> float | int:
    value = float(text)
    return int(value) if value.is_integer() else value


def _evidence(issue: dict, result: dict) -> str:
    """Что именно увидела проверка: сертификат, код ответа и время."""
    parts = [f"{k}: {v}" for k, v in issue["evidence"].items() if v]
    http = result["http"] or {}
    if http.get("hops") and not issue["code"].startswith("TLS"):
        answers = " → ".join(str(h["status"] or h["error"]) for h in http["hops"])
        parts.append(f"ответ сервера: {answers}, {http.get('total_ms') or 0} мс")
    return "; ".join(parts) or "соединение не установлено"


def _row(r: dict, cfg: dict) -> list:
    cert = (r["tls"] or {}).get("cert")
    until = fmt_local(dt.datetime.fromisoformat(cert["not_after"]), cfg, with_time=False) if cert else "нет"
    took = (r["http"] or {}).get("total_ms")
    return [r["name"], r["url"], STATUS[r["status"]], until, round(took / 1000, 1) if took else "—", r["owner"]]


def _certificates(run: dict, now: dt.datetime) -> list[Bar]:
    bars = []
    for r in run["results"]:
        cert = (r["tls"] or {}).get("cert")
        if cert:
            days = (dt.datetime.fromisoformat(cert["not_after"]) - now).days
            tone = "bad" if days < 3 else "warn" if days <= 14 else "good"
            bars.append(Bar(r["name"], max(0, min(days, 90)), "истёк" if days < 0 else f"{days} дн.", tone))
    return sorted(bars, key=lambda b: b.value)


def _tasks(events: list[dict], now: dt.datetime, cfg: dict) -> list[Draft]:
    """Одно поручение на отдел — только о том, о чём ещё не сообщали или пора напомнить."""
    by_owner: dict[str, list[dict]] = {}
    for e in events:
        if e["type"] != "resolved":
            by_owner.setdefault(e["issue"]["owner"], []).append(e)
    drafts = []
    for owner, group in by_owner.items():
        group.sort(key=lambda e: -SEVERITY_ORDER[e["issue"]["severity"]])
        body = "\n\n".join(f"{n}. {EVENT[e['type']]}: {e['issue']['title']}\n{e['issue']['details']}\n"
                           f"Что сделать: {e['issue']['hint']}" for n, e in enumerate(group, start=1))
        title = group[0]["issue"]["title"] if len(group) == 1 else \
            f"Исправить {plural(len(group), 'проблему', 'проблемы', 'проблем')}"
        drafts.append(Draft("task", title,
                            body, owner, f"Автоматическая проверка {fmt_local(now, cfg)}: "
                            + "; ".join(e["issue"]["url"] for e in group)))
    return drafts


AGENT = SiteWatchdog()
