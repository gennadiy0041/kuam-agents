"""Командная строка сторожа.

  python -m site_watchdog check   [--config config.json] [--no-notify]
  python -m site_watchdog crawl   [--config config.json]
  python -m site_watchdog audit   [--config config.json] [--prepare-only | --ingest FILE] [--no-notify]
  python -m site_watchdog weekly  [--config config.json] [--no-notify]   (check + crawl + audit)

Коды возврата: 0 — всё в порядке; 1 — есть предупреждения; 2 — есть критичные проблемы;
3 — ИИ-аудит не выполнен; 4 — у самого сторожа нет связи (проверка отложена);
5 — уже идёт другой запуск; 6 — файл состояния занят другой программой (запуск пропущен);
10 — сбой программы (текст в alerts/CRASH-*.md).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import traceback
from pathlib import Path
from urllib.parse import urlsplit

from .checks import SEVERITY_ORDER, SEVERITY_RU, run_checks
from .config import fmt_local, load_config, resolve_path
from .net import tcp_reachable
from .notify import dispatch_events
from .report import alert_text, status_report
from .state import RunLock, StateUnavailable, commit, decide, load_state, save_state

UNREACHABLE = {"DNS_FAIL", "CONNECT_FAIL"}


def _write_json(path: Path, data) -> None:
    with path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1, default=str)


def _probes(cfg: dict) -> list[str]:
    """Опорные узлы для проверки собственной связи — включая адреса каналов оповещения:
    если Telegram или почтовый сервер доступны, авария на стороне вуза, и о ней надо сообщить."""
    probes = list(cfg.get("connectivity_probes", []))
    tg = cfg["notify"].get("telegram", {})
    if tg.get("enabled"):
        parts = urlsplit(str(tg.get("api_base", "https://api.telegram.org")))
        if parts.hostname:
            probes.insert(0, f"{parts.hostname}:{parts.port or (443 if parts.scheme == 'https' else 80)}")
    em = cfg["notify"].get("email", {})
    if em.get("enabled") and em.get("smtp_host"):
        probes.insert(0, f"{em['smtp_host']}:{int(em.get('smtp_port', 587))}")
    return probes


def _render(cfg: dict, now: dt.datetime):
    def render(events: list[dict], notes: list[str]) -> tuple[str, str]:
        worst_ev = max((SEVERITY_ORDER[e["issue"]["severity"]] for e in events), default=0)
        label = next(k for k, v in SEVERITY_ORDER.items() if v == worst_ev)
        subject = f"[{SEVERITY_RU[label]}] Сторож сайтов {cfg['organization']}: событий {len(events)}"
        return alert_text(events, cfg, now, notes=notes), subject
    return render


def cmd_check(cfg: dict, notify: bool, now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    reports = resolve_path(cfg, "reports")
    state_dir = resolve_path(cfg, "state")
    alerts_dir = resolve_path(cfg, "alerts")
    run = run_checks(cfg, now)  # проверки идут без замка — он нужен только на работу с состоянием

    history = reports / "history"
    history.mkdir(exist_ok=True)
    _write_json(history / f"status-{now.strftime('%Y%m%d-%H%M%S')}.json", run)

    reachable_any = any(not any(i["code"] in UNREACHABLE for i in r["issues"]) for r in run["results"])
    if run["results"] and not reachable_any and not tcp_reachable(_probes(cfg)):
        print(f"Проверка {fmt_local(now, cfg)}: у сторожа нет связи с сетью — не отвечают ни проверяемые адреса, "
              "ни опорные узлы, ни каналы оповещения. Состояние не меняется, сообщить всё равно нельзя.")
        return 4

    _write_json(reports / "status-latest.json", run)
    (reports / "status-latest.md").write_text(status_report(run, cfg), encoding="utf-8")

    state_path = state_dir / "state.json"
    with RunLock(state_dir / "state.lock", wait_sec=180, stale_sec=900):
        try:
            state, note = load_state(state_path, readonly=not notify)
        except StateUnavailable as exc:
            print(f"Пропуск: {exc}. Состояние не прочитано — чтобы не прислать дубли, оповещения отложены.")
            return 6
        events, new_state = decide(state, run, cfg, now)
        if note:
            from .state import channels
            new_state["pending_notes"].append({"text": note, "channels": channels(cfg)})
        if not notify:
            print(f"Событий для оповещения: {len(events)} (флаг --no-notify: не отправлены, состояние не изменено)")
        else:
            notes = new_state["pending_notes"]
            if events or notes:
                log, delivered = dispatch_events(cfg, alerts_dir, events, notes, now, _render(cfg, now))
                for line in log:
                    print("  оповещение:", line)
                needed = {ch for e in events for ch in e["channels"]}
                missed = needed - delivered
                if missed:
                    print(f"  ВНИМАНИЕ: не доставлено в {', '.join(sorted(missed))} — повторю при следующем запуске")
                new_state = commit(new_state, events, now, delivered)
            where = save_state(state_path, new_state)
            if where == "fallback":
                print("  ВНИМАНИЕ: state.json занят другой программой — состояние записано в запасной файл")
            print(f"Событий для оповещения: {len(events)}")

    print(f"Проверка {fmt_local(now, cfg)}: итог — {SEVERITY_RU[run['status']]}")
    for r in run["results"]:
        print(f"  {SEVERITY_RU[r['status']]:<11} {r['url']}")
        for issue in r["issues"]:
            print(f"      - {issue['title']}")
    print(f"Отчёт: {reports / 'status-latest.md'}")
    return 2 if run["status"] == "critical" else (1 if run["status"] in ("high", "warning") else 0)


def _crash_report(cfg: dict | None, exc: BaseException) -> None:
    text = "Сторож сайтов: сбой программы\n\n" + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    print(text, file=sys.stderr)
    try:
        alerts = resolve_path(cfg, "alerts") if cfg else Path(__file__).resolve().parent.parent / "alerts"
        alerts.mkdir(parents=True, exist_ok=True)
        (alerts / f"CRASH-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.md").write_text(text, encoding="utf-8")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="site_watchdog", description="Сторож сайтов и сервисов КУАМ")
    parser.add_argument("command", choices=["check", "crawl", "audit", "weekly"])
    parser.add_argument("--config", default=str(Path(__file__).resolve().parent.parent / "config.json"))
    parser.add_argument("--no-notify", action="store_true", help="не рассылать оповещения и не менять состояние")
    parser.add_argument("--prepare-only", action="store_true", help="audit: только подготовить вход для ИИ")
    parser.add_argument("--ingest", help="audit: принять готовый JSON-ответ ИИ из файла")
    args = parser.parse_args(argv)
    notify = not args.no_notify
    cfg = None
    try:
        cfg = load_config(args.config)
        if args.command == "check":
            return cmd_check(cfg, notify=notify)
        from . import weekly  # импорт по требованию: обход и аудит нужны реже
        if args.command == "weekly":
            cmd_check(cfg, notify=notify)
        # Обход и аудит не трогают состояние оповещений: у них свой замок, ежечасные проверки не ждут
        with RunLock(resolve_path(cfg, "state") / "weekly.lock", wait_sec=60, stale_sec=4 * 3600):
            if args.command == "crawl":
                return weekly.cmd_crawl(cfg)
            if args.command == "audit":
                return weekly.cmd_audit(cfg, prepare_only=args.prepare_only, ingest=args.ingest, notify=notify)
            weekly.cmd_crawl(cfg)
            return weekly.cmd_audit(cfg, notify=notify)
    except RuntimeError as exc:
        if "уже выполняется" in str(exc):
            print(f"Пропуск: {exc}")
            return 5
        _crash_report(cfg, exc)
        return 10
    except Exception as exc:  # noqa: BLE001 — любой сбой фиксируем файлом, а не молчанием
        _crash_report(cfg, exc)
        return 10


if __name__ == "__main__":
    sys.exit(main())
