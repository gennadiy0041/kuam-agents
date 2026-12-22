"""Еженедельный цикл: обход сайтов → ИИ-аудит → отчёт со списком правок."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from urllib.parse import urlsplit

from .audit import AUDIT_SCHEMA, AuditError, build_user_content, run_api, system_prompt, validate
from .checks import SEVERITY_ORDER, SEVERITY_RU
from .config import fmt_local, local_tz, resolve_path
from .crawl import crawl_site
from .notify import dispatch

SEV_AI_RU = {"high": "ВАЖНО", "medium": "СРЕДНЕ", "low": "МЕЛОЧЬ"}


def _dump(path: Path, data) -> None:
    with path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1, default=str)


def _load(path: Path):
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def cmd_crawl(cfg: dict, now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(local_tz(cfg)).date()
    crawl_dir = resolve_path(cfg, "reports") / "crawl"
    crawl_dir.mkdir(exist_ok=True)
    all_facts = []
    for target in cfg["targets"]:
        if not target.get("crawl"):
            continue
        print(f"Обход {target['url']} (до {cfg['crawl']['max_pages']} страниц, пауза {cfg['crawl']['delay_sec']} с)…")
        facts = crawl_site(target["url"], cfg, today=today, ca_file=cfg.get("ca_file"),
                           resolve_map=cfg.get("resolve"))
        facts["target_name"] = target["name"]
        all_facts.append(facts)
        host = urlsplit(target["url"]).hostname
        _dump(crawl_dir / f"facts-{host}-{now.strftime('%Y%m%d')}.json", facts)
        if facts["start_error"]:
            print(f"  не обойдён: {facts['start_error'].get('error') or facts['start_error'].get('status')}")
        else:
            print(f"  страниц: {facts['pages_ok']}, ошибок: {facts['pages_failed']}, "
                  f"последняя дата: {facts['latest_date_on_site']}")
    _dump(crawl_dir / "facts-latest.json", all_facts)
    return 0


def _site_facts_lines(facts: dict) -> list[str]:
    if facts["start_error"]:
        err = facts["start_error"]
        return [f"- **{facts['site']}** не обойдён: {err.get('error') or 'ответ ' + str(err.get('status'))}. "
                "Данные сайта не запрашивались."]
    lines = [f"- **{facts['site']}**: обойдено страниц {facts['pages_ok']}"
             + (f" (лимит, ещё {facts['not_crawled_left_in_queue']} в очереди)" if facts["limit_reached"] else "")
             + f", недоступных ссылок {facts['pages_failed']}, {facts['robots']}."]
    if facts["latest_date_on_site"]:
        lines.append(f"  - Самая свежая дата на страницах: {facts['latest_date_on_site']} ({facts['latest_date_url']}).")
    if facts["copyright_years_in_footer"]:
        lines.append(f"  - Годы в знаке ©: {', '.join(map(str, facts['copyright_years_in_footer']))}.")
    if facts["insecure_links"]:
        lines.append(f"  - Ссылок без шифрования или на IP-адреса: {len(facts['insecure_links'])}.")
    if facts["thin_pages"]:
        lines.append(f"  - Страниц почти без собственного текста (< 300 знаков): {len(facts['thin_pages'])}.")
    skipped = facts.get("redirects_not_followed") or {}
    if skipped or facts.get("disallowed_by_robots"):
        lines.append(f"  - Не запрашивались: запрещено robots.txt — {facts.get('disallowed_by_robots', 0)}, "
                     f"перенаправления на документы, чужие сайты или другую схему — "
                     f"{sum(v for k, v in skipped.items() if k != 'robots')}.")
    return lines


def render_weekly(cfg: dict, now: dt.datetime, facts_list: list[dict], status_run: dict | None,
                  audit: dict | None, audit_note: str, problems: list[str]) -> str:
    parts = [f"# Еженедельный отчёт сторожа сайтов {cfg['organization']} — {fmt_local(now, cfg, with_time=False)}", ""]
    parts += ["## Главное", ""]
    if audit:
        parts += [audit["summary"], ""]
    else:
        parts += ["ИИ-аудит в этот раз не выполнен (см. раздел «Ограничения»). Ниже — факты, собранные программой.", ""]

    parts += ["## 1. Доступность и сертификаты", ""]
    if status_run:
        issues = sorted((i for r in status_run["results"] for i in r["issues"]),
                        key=lambda i: -SEVERITY_ORDER[i["severity"]])
        if issues:
            for i in issues:
                parts.append(f"- [{SEVERITY_RU[i['severity']]}] {i['title'].rstrip('.')}. Ответственный: {i['owner']}.")
        else:
            parts.append("- Все адреса доступны, сертификаты в порядке.")
        parts.append(f"\nПроверка от {fmt_local(dt.datetime.fromisoformat(status_run['checked_at']), cfg)}; "
                     "подробности — в reports/status-latest.md.")
    else:
        parts.append("- Данных проверки нет.")
    parts.append("")

    parts += ["## 2. Содержание сайтов: что исправить", ""]
    if audit and audit["findings"]:
        by_addr: dict[str, list[dict]] = {}
        for f in audit["findings"]:
            by_addr.setdefault(f["addressee"], []).append(f)
        n = 0
        for addr, items in by_addr.items():
            parts += [f"### {addr}", ""]
            for f in items:
                n += 1
                urls = ", ".join(f["urls"][:4]) + (" и др." if len(f["urls"]) > 4 else "")
                parts += [f"{n}. **[{SEV_AI_RU[f['severity']]}] {f['problem']}**",
                          f"   - Где: {urls}",
                          f"   - Доказательство: {f['evidence']}",
                          f"   - Что сделать: {f['fix']}", ""]
    elif audit:
        parts += ["Замечаний к содержанию нет.", ""]
    else:
        parts += ["Список правок не составлен — ИИ-аудит не выполнялся.", ""]
    parts += ["Факты обхода:", ""]
    for facts in facts_list:
        parts += _site_facts_lines(facts)
    parts.append("")

    parts += ["## 3. Обязательные публикации и требования аккредиторов", "",
              "| Требование | Источник | Статус | Комментарий |", "|---|---|---|---|"]
    statuses = {c["id"]: c for c in (audit or {}).get("checklist", [])}
    for item in cfg.get("checklist", []):
        st = statuses.get(item["id"])
        if st:
            status, comment = st["status"], st["comment"]
        else:
            found = sum(next((c["pages_found"] for c in f["checklist"] if c["id"] == item["id"]), 0) for f in facts_list)
            status = "не проверено"
            comment = f"совпадений на страницах: {found}; без ИИ-аудита вывод не делается"
        parts.append(f"| {item['item']} | {item['source']} | {status} | {comment.replace('|', '/')} |")
    parts.append("")

    parts += ["## 4. Что проверено и ограничения", ""]
    parts.append(f"- ИИ-аудит: {audit_note}")
    for p in problems:
        parts.append(f"- Проверка фактов: {p}")
    parts.append("- Обход учитывает robots.txt, делает паузу между запросами и не скачивает документы (PDF, DOCX).")
    parts.append("- Страницы, не попавшие в обход из-за лимита, не оценивались.")
    return "\n".join(parts) + "\n"


def _finish(cfg: dict, now: dt.datetime, facts_list, status_run, audit, note, problems, notify=True) -> Path:
    out_dir = resolve_path(cfg, "reports")
    text = render_weekly(cfg, now, facts_list, status_run, audit, note, problems)
    path = out_dir / f"weekly-{now.astimezone(local_tz(cfg)).strftime('%Y-%m-%d')}.md"
    path.write_text(text, encoding="utf-8")
    (out_dir / "weekly-latest.md").write_text(text, encoding="utf-8")
    if notify:
        n = len(audit["findings"]) if audit else 0
        high = sum(1 for f in audit["findings"] if f["severity"] == "high") if audit else 0
        head = audit["summary"] if audit else "ИИ-аудит не выполнен; отчёт содержит только факты."
        msg = (f"Недельный отчёт сторожа сайтов {cfg['organization']}: замечаний к содержанию {n} (важных {high}).\n\n"
               f"{head}\n\nПолный отчёт: {path.name}")
        log, _delivered = dispatch(cfg, resolve_path(cfg, "alerts"), msg,
                                   f"Недельный отчёт сторожа сайтов {cfg['organization']}", now)
        for line in log:
            print("  оповещение:", line)
    print(f"Недельный отчёт: {path}")
    return path


def _inputs(cfg: dict):
    reports = resolve_path(cfg, "reports")
    facts_path = reports / "crawl" / "facts-latest.json"
    if not facts_path.exists():
        raise AuditError("нет фактов обхода — сначала выполните crawl")
    facts_list = _load(facts_path)
    status_path = reports / "status-latest.json"
    status_run = _load(status_path) if status_path.exists() else None
    return facts_list, status_run


def cmd_audit(cfg: dict, *, prepare_only: bool = False, ingest: str | None = None,
              now: dt.datetime | None = None, notify: bool = True) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        facts_list, status_run = _inputs(cfg)
    except AuditError as exc:
        print(f"Аудит невозможен: {exc}")
        return 3
    audit_dir = resolve_path(cfg, "reports") / "audit"
    audit_dir.mkdir(exist_ok=True)
    system, user = system_prompt(), build_user_content(facts_list, status_run, cfg)

    if prepare_only:
        result_path = audit_dir / "audit-result.json"
        doc = ["# Вход для ИИ-аудита", "",
               "Инструкция исполнителю: выполни задание из раздела «Системная инструкция» над данными из раздела "
               f"«Данные». Ответ — один JSON-объект строго по схеме из раздела «Схема». Сохрани его в файл "
               f"`{result_path}` и выполни `python -m site_watchdog audit --ingest \"{result_path}\"`.", "",
               "## Системная инструкция", "", system, "", "## Схема", "", "```json",
               json.dumps(AUDIT_SCHEMA, ensure_ascii=False, indent=1), "```", "", "## Данные", "", user]
        (audit_dir / "audit-input.md").write_text("\n".join(doc), encoding="utf-8")
        print(f"Вход для ИИ подготовлен: {audit_dir / 'audit-input.md'}")
        return 0

    if ingest:
        try:
            with Path(ingest).open(encoding="utf-8-sig") as fh:
                raw = json.load(fh)
            audit, problems = validate(raw, facts_list, cfg)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, AuditError) as exc:
            print(f"Ответ ИИ не принят: {exc}")
            _finish(cfg, now, facts_list, status_run, None, f"ответ внешнего исполнителя не принят ({exc})", [], notify)
            return 3
        _dump(audit_dir / f"audit-{now.strftime('%Y%m%d-%H%M%S')}.json", audit)
        _finish(cfg, now, facts_list, status_run, audit,
                "выполнен внешним исполнителем (Claude) по тем же инструкциям и схеме", problems, notify)
        return 0

    try:
        raw = run_api(cfg, system, user)
        audit, problems = validate(raw, facts_list, cfg)
    except AuditError as exc:
        print(f"ИИ-аудит не выполнен: {exc}")
        _finish(cfg, now, facts_list, status_run, None, f"не выполнен — {exc}", [], notify)
        return 3
    _dump(audit_dir / f"audit-{now.strftime('%Y%m%d-%H%M%S')}.json", audit)
    _finish(cfg, now, facts_list, status_run, audit, f"выполнен через Claude API, модель {cfg['audit']['model']}",
            problems, notify)
    return 0


def cmd_weekly(cfg: dict, notify: bool = True) -> int:
    from .__main__ import cmd_check
    cmd_check(cfg, notify=notify)
    cmd_crawl(cfg)
    return cmd_audit(cfg, notify=notify)
