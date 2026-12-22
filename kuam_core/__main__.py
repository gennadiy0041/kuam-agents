"""Командная строка: python -m kuam_core <команда>."""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import logging
import shutil
import sys
from pathlib import Path

from . import passport
from .auth import Auth
from .contract import InputError
from .runner import ROOT, Runner, _unique, temp_runner


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="python -m kuam_core", description="ИИ-агенты для КУАМ")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="открыть веб-панель")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8800)
    serve.add_argument("--watch", type=int, default=30, metavar="СЕК", help="проверять папки inbox, 0 — не проверять")
    serve.add_argument("--keep-days", type=int, default=90, help="через сколько дней удалять запуски, 0 — не удалять")

    serve.add_argument("--cert", help="файл сертификата HTTPS: нужен, если панель открыта в сеть")
    serve.add_argument("--key", help="файл ключа к сертификату")

    sub.add_parser("list", help="список агентов")
    demo = sub.add_parser("demo", help="показ на вымышленных данных")
    demo.add_argument("agent", nargs="?", help="ключ агента; без ключа — все")
    run = sub.add_parser("run", help="запустить агента на файлах")
    run.add_argument("agent")
    run.add_argument("--file", action="append", default=[], metavar="ВХОД=ПУТЬ")
    run.add_argument("--param", action="append", default=[], metavar="ИМЯ=ЗНАЧЕНИЕ")
    sub.add_parser("tick", help="один проход по папкам inbox (для планировщика)")
    user = sub.add_parser("add-user", help="создать учётную запись")
    user.add_argument("login")
    user.add_argument("--name", required=True)
    user.add_argument("--admin", action="store_true")
    user.add_argument("--agents", default="", help="ключи через запятую или *")
    user.add_argument("--confidential", action="store_true", help="уполномоченный: может скачивать закрытые файлы")
    sub.add_parser("verify-journal", help="проверить, что журнал не меняли")
    static = sub.add_parser("export-demo", help="собрать статическую демонстрацию")
    static.add_argument("folder", type=Path)
    static.add_argument("--repo", default="", help="адрес репозитория: рядом с папкой появится презентация index.html")
    args = parser.parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except InputError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2


def _serve(args) -> int:
    import uvicorn

    from .web.app import create_app
    runner = Runner()
    network = args.host not in ("127.0.0.1", "localhost", "::1")
    if network and not (args.cert and args.key):
        print("По сети пароли нельзя передавать открыто. Укажите --cert и --key или оставьте 127.0.0.1\n"
              "и откройте доступ через веб-сервер вуза с HTTPS (docs/ВНЕДРЕНИЕ.md).", file=sys.stderr)
        return 2
    if network and Auth(runner.data_dir).open_mode:
        print("Панель нельзя открыть в сеть без учётных записей. Сначала создайте администратора:\n"
              '  python -m kuam_core add-user admin --name "Администратор" --admin', file=sys.stderr)
        return 2
    print(f"Панель агентов: {'https' if args.cert else 'http'}://{args.host}:{args.port}")
    uvicorn.run(create_app(runner, args.watch, args.keep_days), host=args.host, port=args.port, log_level="warning",
                ssl_certfile=args.cert, ssl_keyfile=args.key)
    return 0


def _list(_) -> int:
    runner = Runner()
    for key, agent in runner.agents.items():
        print(f"{agent.manifest.order:02d}  {key:<20} {agent.manifest.name_ru} — {agent.manifest.tagline}")
    if runner.broken:
        print(f"Не загружены из-за ошибки в коде: {', '.join(runner.broken)}", file=sys.stderr)
    return 1 if runner.broken else 0


def _report(runner: Runner, run_id: str) -> int:
    run = runner.store.run(run_id)
    if run["status"] != "done":
        print(f"[{run['agent']}] не выполнено: {run['error']}", file=sys.stderr)
        return 1
    print(f"[{run['agent']}] {run['summary']}\n  папка: {runner.run_dir(run_id) / 'out'}")
    return 0


def _demo(args) -> int:
    runner = Runner()
    keys = [args.agent] if args.agent else list(runner.agents)
    if unknown := [k for k in keys if k not in runner.agents]:
        raise InputError(f"Нет агента «{unknown[0]}». Список: python -m kuam_core list")
    return max(_report(runner, runner.demo(k, "командная строка")) for k in keys)


def _run(args) -> int:
    runner = Runner()
    if args.agent not in runner.agents:
        raise InputError(f"Нет агента «{args.agent}». Список: python -m kuam_core list")
    pairs = [item.partition("=") for item in args.file]
    known = {s.key for s in runner.agents[args.agent].manifest.inputs}
    for key, _, path in pairs:
        if key not in known:
            raise InputError(f"Нет входа «{key}». Допустимо: {', '.join(sorted(known))}.")
        if not Path(path).is_file():
            raise InputError(f"Файл не найден: {path}")
    params = {k: v for k, _, v in (p.partition("=") for p in args.param)}
    names = sorted(p.key for p in runner.agents[args.agent].manifest.params)
    if unknown := [k for k in params if k not in names]:
        raise InputError(f"Нет параметра «{unknown[0]}». Допустимо: {', '.join(names) or 'параметров нет'}.")
    run_id, folder = runner.prepare()
    files: dict[str, list[Path]] = {}
    for key, _, path in pairs:
        files.setdefault(key, []).append(Path(shutil.copy2(path, _unique(folder / "in", runner.agents[args.agent], key, path))))
    runner.start(run_id, args.agent, files, params, "командная строка", wait=True)
    return _report(runner, run_id)


def _tick(_) -> int:
    runner = Runner()
    started = runner.tick()
    runner.pool.shutdown(wait=True)
    print(f"Запущено агентов: {len(started)}")
    return max((_report(runner, r) for r in started), default=0)


def _add_user(args) -> int:
    runner = Runner()
    agents = tuple(a.strip() for a in args.agents.split(",") if a.strip())
    if unknown := [a for a in agents if a != "*" and a not in runner.agents]:
        raise InputError(f"Нет агента «{unknown[0]}».")
    password = getpass.getpass("Пароль (от 10 символов): ")
    if password != getpass.getpass("Ещё раз: "):
        raise InputError("Пароли не совпали.")
    try:
        Auth(runner.data_dir).add(args.login, password, args.name, args.admin, agents, args.confidential)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    print(f"Учётная запись «{args.login}» создана.")
    return 0


def _verify(_) -> int:
    runner = Runner()
    broken = runner.store.verify_journal() or runner.broken_anchor()
    print("Журнал цел." if broken is None else f"Повреждена запись № {broken}.")
    return 0 if broken is None else 1


def _export(args) -> int:
    """Прогнать всех агентов на вымышленных данных и сохранить страницы как обычный сайт."""
    from .web.view import HERE, View
    runner = temp_runner()
    view, folder = View(runner.agents), args.folder.resolve()
    if folder == ROOT or folder in ROOT.parents:
        raise InputError("Для демонстрации нужна отдельная папка.")
    if folder.exists() and any(folder.iterdir()) and not (folder / "static" / "demo.js").exists():
        raise InputError(f"Папка «{folder}» занята другими файлами.")
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(HERE / "static", folder / "static")
    decks = {p.parent.name for p in (folder.parent / "decks").glob("*/index.html")}
    last, pending = {}, {}
    for key, agent in runner.agents.items():
        run_id = runner.demo(key, "показ")
        run, drafts = runner.store.run(run_id), runner.store.drafts(run_id)
        if run["status"] != "done":
            print(f"{key}: {run['error']}", file=sys.stderr)
            return 1
        last[key], pending[key] = run, len(drafts)
        result = runner.result(run_id)
        page = view.render("run.html", static=True, run=run, m=agent.manifest, r=result, drafts=drafts,
                           deck=key in decks and key)
        (folder / f"{key}.html").write_text(page, encoding="utf-8")
        (folder / "files" / key).mkdir(parents=True)
        passport.build(agent.manifest, folder / "files" / key / "passport.docx", dt.date.today())
        for name in result["files"]:
            shutil.copy2(runner.run_dir(run_id) / "out" / name, folder / "files" / key / name)
    home = view.render("home.html", static=True, agents=list(runner.agents.values()), last=last, pending=pending)
    (folder / "index.html").write_text(home, encoding="utf-8")
    if args.repo:
        deck = view.render("deck.html", static=True, agents=list(runner.agents.values()), decks=decks,
                           repo=args.repo.rstrip("/"), demo=folder.name)
        (folder.parent / "index.html").write_text(deck, encoding="utf-8")
    runner.close()
    print(f"Демонстрация собрана {dt.date.today():%d.%m.%Y}: {folder / 'index.html'}")
    return 0


COMMANDS = {"serve": _serve, "list": _list, "demo": _demo, "run": _run, "tick": _tick, "add-user": _add_user,
            "verify-journal": _verify, "export-demo": _export}

if __name__ == "__main__":
    sys.exit(main())
