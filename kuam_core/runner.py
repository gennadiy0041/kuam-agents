"""Запуск агентов: вручную, по новому файлу в папке и по расписанию."""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

from .ai import AI
from .contract import DATA_CLASSES, Agent, Context, InputError, Param, Result
from .norms import Norms
from .privacy import hide
from .store import Store, now
from .tables import other_sheets, plural, to_decimal, to_text

ROOT = Path(__file__).resolve().parent.parent
SETTLE_SECONDS = 5            # файл в папке должен перестать меняться: его могут ещё копировать
RUN_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")
log = logging.getLogger("kuam")


def agent_folders() -> list[str]:
    return sorted(f.name for f in (ROOT / "agents").iterdir() if (f / "agent.py").exists())


def discover() -> dict[str, Agent]:
    """Найти агентов в папке agents/. Новый агент подключается без правок ядра."""
    found = {}
    for name in agent_folders():
        try:
            agent = importlib.import_module(f"agents.{name}.agent").AGENT
            if agent.manifest.key != name:
                raise RuntimeError(f"ключ агента «{agent.manifest.key}» не совпадает с папкой «{name}»")
            if agent.manifest.data not in DATA_CLASSES:
                raise RuntimeError(f"агент «{name}»: неизвестная категория данных «{agent.manifest.data}»")
        except Exception:                              # ошибка в одном агенте не должна закрывать остальных
            log.exception("агент %s не загружен", name)
            continue
        found[name] = agent
    return dict(sorted(found.items(), key=lambda kv: kv[1].manifest.order))


def safe_name(name: str) -> str:
    """Имя загруженного файла без путей и служебных символов."""
    base = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", Path(str(name).replace("\\", "/")).name).strip(" .")
    stem, suffix = Path(base).stem[:100], Path(base).suffix[:10]
    return (stem or "файл") + suffix


def upload_name(name: str) -> str:
    """Имя файла видят все, кто открывает запуск: «Отчисление Образцова.docx» сохраняем как «Отчисление [ФИО].docx».

    Только для файлов о людях: в досье документ ищут по имени файла, менять его нельзя.
    """
    path = Path(safe_name(unicodedata.normalize("NFC", str(name))))          # macOS хранит «й» двумя знаками
    plain = path.stem.replace("_", " ")
    hidden = hide(plain, lone=True, pairs=True)
    return path.name if hidden == plain else safe_name(hidden + path.suffix)


def check_params(specs: tuple[Param, ...], values: dict[str, str]) -> dict[str, str]:
    result = {}
    for p in specs:
        text = str(values.get(p.key) or p.default).strip()
        if p.kind == "number":
            number = to_decimal(text)
            if number is None:
                raise InputError(f"«{p.title}»: нужно число, а указано «{text}».")
            if (p.minimum is not None and number < p.minimum) or (p.maximum is not None and number > p.maximum):
                limits = " ".join(f"{word} {to_text(limit)}" for word, limit in (("от", p.minimum), ("до", p.maximum))
                                  if limit is not None)
                raise InputError(f"«{p.title}»: допустимо {limits}.")
            text = f"{number.normalize():f}"
        elif p.kind == "date" and text:
            try:
                dt.date.fromisoformat(text)
            except ValueError as exc:
                raise InputError(f"«{p.title}»: нужна дата в виде ГГГГ-ММ-ДД.") from exc
        result[p.key] = text
    return result


class Runner:
    def __init__(self, data_dir: Path | None = None, agents: dict[str, Agent] | None = None, temporary: bool = False):
        self.data_dir = Path(data_dir or os.environ.get("KUAM_DATA") or ROOT / "data").resolve()
        self.temporary = temporary
        self.agents = agents if agents is not None else discover()
        self.broken = [name for name in agent_folders() if name not in self.agents] if agents is None else []
        self.store = Store(self.data_dir / "kuam.sqlite3")
        self._memory = {key: threading.Lock() for key in self.agents}      # два запуска не пишут память агента разом
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent")
        self._stop = threading.Event()

    # ---------- папки ----------
    def run_dir(self, run_id: str) -> Path:
        if not RUN_ID.match(run_id):
            raise ValueError("неверный номер запуска")
        return self.data_dir / "runs" / run_id

    def state_dir(self, key: str) -> Path:
        path = self.data_dir / "state" / key
        path.mkdir(parents=True, exist_ok=True)
        return path

    def new_ai(self, key: str, user: str, run_id: str = "") -> AI:
        return AI(log=lambda event, data: self.store.log(event, user, key, run_id, data),
                  external=self.agents[key].manifest.data == "open")

    def norms(self, key: str, demo: bool = False) -> Norms:
        """Показ идёт на нормах из репозитория, рабочий запуск — с правками вуза из data/norms."""
        return Norms.load(ROOT / "agents" / key, None if demo else self.data_dir / "norms")

    # ---------- запуск ----------
    def prepare(self) -> tuple[str, Path]:
        run_id = f"{now():%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"
        folder = self.run_dir(run_id)
        (folder / "in").mkdir(parents=True)
        (folder / "out").mkdir()
        return run_id, folder

    def demo(self, key: str, user: str, wait: bool = True) -> str:
        run_id, folder = self.prepare()
        agent = self.agents[key]
        files = agent.demo_inputs(folder / "in")
        return self.start(run_id, key, files, agent.demo_params(), user, demo=True, wait=wait)

    def start(self, run_id: str, key: str, files: dict[str, list[Path]], params: dict[str, str], user: str,
              demo: bool = False, wait: bool = False) -> str:
        manifest = self.agents[key].manifest
        try:
            params = check_params(manifest.params, params)
            for spec in manifest.inputs:
                given = files.get(spec.key) or []
                if spec.required and not given:
                    raise InputError(f"Не хватает файла «{spec.title}».")
                if len(given) > 1 and not spec.multiple:
                    raise InputError(f"«{spec.title}»: нужен один файл, а передано {len(given)}.")
                for path in given:
                    if path.suffix.lower() not in spec.formats:
                        raise InputError(f"Файл «{path.name}» не подходит для «{spec.title}». "
                                         f"Нужен формат: {', '.join(f.lstrip('.').upper() for f in spec.formats)}.")
        except InputError:
            shutil.rmtree(self.run_dir(run_id), ignore_errors=True)
            raise
        self.store.add_run(run_id, key, user, demo, {k: [p.name for p in v] for k, v in files.items()}, params)
        self.store.log("run_started", user, key, run_id, {"demo": demo, "files": sum(len(v) for v in files.values())})
        future = self.pool.submit(self._execute, run_id, key, files, params, user, demo)
        if wait:
            future.result()
        return run_id

    def _execute(self, run_id: str, key: str, files, params, user: str, demo: bool) -> None:
        agent, folder = self.agents[key], self.run_dir(run_id)
        started = time.monotonic()
        try:
            today = (agent.demo_date() if demo else None) or now().date()
            state = folder / "state" if demo else self.state_dir(key)
            state.mkdir(exist_ok=True)
            ctx = Context(folder / "out", today, self.new_ai(key, user, run_id), demo, state, self.norms(key, demo))
            with nullcontext() if demo else self._memory[key]:
                result = agent.run(files, params, ctx)
            if table := ctx.norms.table():
                result.tables.append(table)
            for spec in agent.manifest.inputs:              # без имён файлов и листов: в них бывают ФИО студентов
                group = files.get(spec.key) or []
                for n, path in enumerate(group, start=1):
                    if sheets := other_sheets(path):
                        which = f"«{spec.title}»" + (f", файл {n} из {len(group)}" if len(group) > 1 else "")
                        result.notes.append(f"{which}: прочитан только первый лист. Данные есть ещё на "
                                            f"{plural(len(sheets), 'листе', 'листах', 'листах')}. "
                                            "Если они нужны, перенесите их на первый.")
            result.notes += [*ctx.norms.notes(), ctx.ai.status()]
            result.check()
            self._save(run_id, key, result)
            self.store.finish_run(run_id, "done", summary=result.summary)
            self.store.log("run_finished", user, key, run_id,
                           {"seconds": round(time.monotonic() - started, 1), "findings": len(result.findings),
                            "drafts": len(result.drafts)})
        except InputError as exc:
            shutil.rmtree(folder / "in", ignore_errors=True)       # файл не подошёл: копия на сервере не нужна
            self.store.finish_run(run_id, "failed", error=str(exc))
            self.store.log("run_failed", user, key, run_id, {"reason": "входные файлы"})
        except Exception as exc:                       # сбой одного агента не должен ронять сервер
            log.exception("агент %s, запуск %s", key, run_id)
            self.store.finish_run(run_id, "failed", error="Внутренняя ошибка агента. Подробности записаны в журнал сервера.")
            self.store.log("run_failed", user, key, run_id, {"reason": type(exc).__name__})

    def _save(self, run_id: str, key: str, result: Result) -> None:
        data, path = result.to_dict(), self.run_dir(run_id) / "result.json"
        temp = path.with_suffix(".tmp")            # страница запуска может читать файл в эту же секунду
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=_plain), encoding="utf-8")
        _retry(lambda: os.replace(temp, path))
        self.store.add_drafts(run_id, key, data["drafts"])

    def result(self, run_id: str) -> dict | None:
        path = self.run_dir(run_id) / "result.json"
        return json.loads(_retry(lambda: path.read_text(encoding="utf-8"))) if path.exists() else None

    def delete(self, run_id: str, user: str) -> None:
        run = self.store.run(run_id)
        shutil.rmtree(self.run_dir(run_id), ignore_errors=True)
        self.store.delete_run(run_id)
        self.store.log("run_deleted", user, run["agent"] if run else "", run_id)

    def cleanup(self, keep_days: int) -> int:
        """Удалить старые запуски вместе с файлами. У агентов с персональными данными чистится и папка inbox."""
        before = now() - dt.timedelta(days=keep_days)
        old = self.store.old_runs(before.isoformat(timespec="seconds"))
        for run_id in old:
            self.delete(run_id, "очистка по сроку")
        yesterday = f"{now() - dt.timedelta(days=1):%Y%m%d-%H%M%S}"
        for folder in (self.data_dir / "runs").glob("*"):     # загрузка оборвалась или файл был открыт при удалении
            if RUN_ID.match(folder.name) and folder.name < yesterday and not self.store.run(folder.name):
                shutil.rmtree(folder, ignore_errors=True)
        for key, agent in self.agents.items():
            if agent.manifest.data == "personal":
                for path in (p for group in self._inbox_files(key).values() for p in group):
                    if path.stat().st_mtime < before.timestamp():
                        path.unlink()
                        self.store.log("inbox_cleaned", "очистка по сроку", key, "", {"file": path.name})
        return len(old)

    def anchor(self) -> None:
        """Записать последний хеш журнала во внешний файл с другими правами: переписать журнал незаметно не выйдет."""
        target, last = os.environ.get("KUAM_ANCHOR"), self.store.last_entry()
        if target and last:
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(f"{now():%Y-%m-%dT%H:%M:%S} {last[0]} {last[1]}\n")

    def broken_anchor(self) -> int | None:
        """Номер первой записи журнала, которая не совпала с внешним файлом."""
        target = os.environ.get("KUAM_ANCHOR")
        if target and Path(target).exists():
            for line in Path(target).read_text(encoding="utf-8").splitlines():
                _, number, digest = line.split()
                if self.store.entry_hash(int(number)) != digest:
                    return int(number)
        return None

    # ---------- самостоятельная работа ----------
    def inbox(self, key: str) -> dict[str, list[Path]]:
        """Файлы, которые подразделение положило в папку агента: data/inbox/<агент>/<вход>/."""
        multiple = {s.key: s.multiple for s in self.agents[key].manifest.inputs}
        return {k: files if multiple[k] else files[-1:] for k, files in self._inbox_files(key).items()}

    def _inbox_files(self, key: str) -> dict[str, list[Path]]:
        result = {}
        for spec in self.agents[key].manifest.inputs:
            folder = self.data_dir / "inbox" / key / spec.key
            folder.mkdir(parents=True, exist_ok=True)
            files = sorted((p for p in folder.iterdir()
                            if p.is_file() and p.suffix.lower() in spec.formats and not p.name.startswith(("~$", "."))),
                           key=_arrived)
            if files:
                result[spec.key] = files
        return result

    def tick(self) -> list[str]:
        """Один проход: запустить агентов, у которых появились новые файлы или подошёл срок."""
        started = []
        for key, agent in self.agents.items():
            m, files = agent.manifest, self.inbox(key)
            if any(s.required and s.key not in files for s in m.inputs) or (m.inputs and not files):
                continue
            stats = [(p, p.stat()) for group in files.values() for p in group]
            if any(time.time() - s.st_mtime < SETTLE_SECONDS for _, s in stats):
                continue
            signature = hashlib.sha256("|".join(f"{p.name}:{s.st_size}:{s.st_mtime_ns}" for p, s in stats).encode()).hexdigest()
            previous, last = self.store.watch_state(key)
            due = bool(m.schedule_hours) and (
                not last or now() - dt.datetime.fromisoformat(last) >= dt.timedelta(hours=m.schedule_hours or 0))
            if not ((m.inputs and signature != previous) or due):
                continue
            run_id, folder = self.prepare()
            try:
                copies = {k: [Path(shutil.copy2(p, _unique(folder / "in", agent, k, p.name))) for p in group]
                          for k, group in files.items()}
            except OSError:                        # файл открыт в другой программе: попробуем в следующий раз
                log.warning("агент %s: файл в папке занят", key)
                shutil.rmtree(folder, ignore_errors=True)
                continue
            self.store.set_watch_state(key, signature)
            try:
                started.append(self.start(run_id, key, copies, {}, "расписание"))
            except InputError as exc:
                self.store.log("watch_rejected", "расписание", key, "", {"reason": str(exc)})
        return started

    def watch(self, every_seconds: int = 30, keep_days: int = 0) -> None:
        cleaned = None
        while not self._stop.is_set():
            try:
                self.tick()
                if cleaned != now().date():
                    if keep_days:
                        self.cleanup(keep_days)
                    self.anchor()
                    cleaned = now().date()
            except Exception:
                log.exception("проход по папкам")
            self._stop.wait(every_seconds)

    def close(self) -> None:
        self._stop.set()
        self.pool.shutdown(wait=True)
        if self.temporary:
            shutil.rmtree(self.data_dir, ignore_errors=True)


def _arrived(path: Path) -> float:
    """Когда файл появился в папке: при копировании дата изменения остаётся старой."""
    stat = path.stat()
    return max(stat.st_mtime, stat.st_ctime)


def _retry(action):
    """Windows не даёт открыть файл ровно в тот миг, когда его заменяют: подождать и повторить."""
    for _ in range(20):
        try:
            return action()
        except PermissionError:
            time.sleep(0.05)
    return action()


def _unique(folder: Path, agent: Agent, key: str, name: str) -> Path:
    target = folder / key
    target.mkdir(exist_ok=True)
    path, n = target / (upload_name if agent.manifest.data == "personal" else safe_name)(name), 2
    first = path
    while path.exists():
        path, n = target / f"{first.stem} ({n}){first.suffix}", n + 1
    return path


def _plain(value):
    if isinstance(value, (dt.date, dt.datetime)):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, Path):
        return value.name
    return float(value) if hasattr(value, "as_tuple") else str(value)


def temp_runner(agents: dict[str, Agent] | None = None) -> Runner:
    """Чистое хранилище для тестов и сборки демонстрации. Папка удаляется вызовом close()."""
    return Runner(Path(tempfile.mkdtemp(prefix="kuam-")), agents, temporary=True)
