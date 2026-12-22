"""Человекочитаемые отчёты и тексты оповещений (Markdown)."""

from __future__ import annotations

import datetime as dt

from .checks import SEVERITY_ORDER, SEVERITY_RU
from .config import fmt_local

EVENT_RU = {"new": "Новая проблема", "escalated": "Стало хуже", "reminder": "Напоминание: не исправлено",
            "resolved": "Восстановлено"}


def _issue_block(issue: dict) -> str:
    lines = [f"**[{SEVERITY_RU[issue['severity']]}] {issue['title']}**", "",
             issue["details"], "", f"Что сделать: {issue['hint']}", "",
             f"Ответственный: {issue['owner']}. Адрес: {issue['url']}"]
    if issue.get("evidence"):
        lines.append("")
        lines.extend(f"- {k}: {v}" for k, v in issue["evidence"].items())
    return "\n".join(lines)


def status_report(run: dict, cfg: dict) -> str:
    now = dt.datetime.fromisoformat(run["checked_at"])
    results = run["results"]
    issues = sorted((i for r in results for i in r["issues"]),
                    key=lambda i: -SEVERITY_ORDER[i["severity"]])
    counts = {s: sum(1 for r in results if r["status"] == s) for s in SEVERITY_ORDER}
    parts = [f"# Сайты и сервисы {cfg['organization']}: состояние на {fmt_local(now, cfg)} ({cfg['utc_offset_hours']:+d} UTC)", ""]
    summary = [f"{SEVERITY_RU[s].lower()}: {counts[s]}" for s in ("critical", "high", "warning", "notice", "ok") if counts[s]]
    parts += [f"Проверено адресов: {len(results)}. " + ", ".join(summary) + ".", ""]

    action = [i for i in issues if SEVERITY_ORDER[i["severity"]] >= SEVERITY_ORDER["warning"]]
    notice = [i for i in issues if i["severity"] == "notice"]
    if action:
        parts += ["## Требует действий", ""]
        for issue in action:
            parts += [_issue_block(issue), "", "---", ""]
    if notice:
        parts += ["## К сведению", ""]
        for issue in notice:
            parts += [f"- {issue['title']}. {issue['details']}"]
        parts.append("")

    parts += ["## Все адреса", "", "| Адрес | Состояние | Сертификат до | Ответ | Время |", "|---|---|---|---|---|"]
    for r in results:
        cert_until = "—"
        if r["tls"] and r["tls"].get("cert"):
            cert_until = fmt_local(dt.datetime.fromisoformat(r["tls"]["cert"]["not_after"]), cfg, with_time=False)
        answer, took = "—", "—"
        if r["http"]:
            hops = r["http"]["hops"]
            answer = " → ".join(str(h["status"]) if h["status"] else "ошибка" for h in hops) or "—"
            if r["http"]["total_ms"] is not None:
                took = f"{r['http']['total_ms'] / 1000:.1f} с"
        elif r["tls"] and not r["tls"]["verified"]:
            answer = "не запрашивался (TLS не прошёл проверку)"
        parts.append(f"| {r['url']} | {SEVERITY_RU[r['status']]} | {cert_until} | {answer} | {took} |")
    parts += ["", "_Данные сайтов запрашиваются только по проверенному защищённому соединению. При ошибке "
              "сертификата он лишь читается для диагностики._"]
    return "\n".join(parts) + "\n"


def alert_text(events: list[dict], cfg: dict, now: dt.datetime, notes: list[str] | None = None) -> str:
    """Короткое сообщение для мессенджера/почты по набору событий одного запуска."""
    lines = [f"Сторож сайтов {cfg['organization']} — {fmt_local(now, cfg)}", ""]
    for note in notes or []:
        lines += [f"[СЛУЖЕБНОЕ] {note}", ""]
    order = {"escalated": 0, "new": 1, "reminder": 2, "resolved": 3}
    for ev in sorted(events, key=lambda e: (order[e["type"]], -SEVERITY_ORDER[e["issue"]["severity"]])):
        issue = ev["issue"]
        if ev["type"] == "resolved":
            lines.append(f"[ВОССТАНОВЛЕНО] {issue['title']}")
            lines.append("")
            continue
        since = ""
        if ev["type"] == "reminder":
            first = dt.datetime.fromisoformat(ev["first_seen"])
            since = f" (с {fmt_local(first, cfg)})"
        lines.append(f"[{SEVERITY_RU[issue['severity']]}] {EVENT_RU[ev['type']]}{since}: {issue['title']}")
        lines.append(issue["details"])
        lines.append(f"Что сделать: {issue['hint']}")
        lines.append(f"Ответственный: {issue['owner']}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"
