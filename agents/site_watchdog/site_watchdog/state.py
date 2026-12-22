"""Память между запусками: какие проблемы открыты и в какой канал о них уже сообщили.

Правила оповещения (отдельно для каждого канала — Telegram, почта; если их нет — файл):
- новая проблема уровня «ВНИМАНИЕ» и выше — сообщить сразу;
- стало хуже, чем было сообщено в этот канал, — сообщить сразу;
- открытая проблема — напомнить, когда прошло renotify_hours для её уровня;
- проблема исчезла — сообщить «восстановлено» в те каналы, куда о ней сообщали;
- «К СВЕДЕНИЮ» — только в отчёт.

Двухфазная запись: decide() вычисляет события; отметки ставит commit() и только для
каналов, которые сообщение действительно приняли. Не принял — событие повторится в нём.

Проверка идёт по уровням (DNS → соединение → TLS → HTTP → содержимое) и останавливается на
первом сбое. Проблемы более глубоких уровней в этот раз проверить нельзя — они переносятся
без ложного «восстановлено». Смена вида сбоя внутри одного «семейства» (например, ответ 502
сменился зависанием) — это продолжение той же аварии, а не новая проблема.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from .checks import LAYERS, OUTAGE_CODES, SEVERITY_ORDER, STOP_CODES, SUPERSEDES

NOTIFY_MIN = "warning"


class StateUnavailable(RuntimeError):
    """Файл состояния временно недоступен (занят другой программой)."""


def channels(cfg: dict) -> list[str]:
    external = [c for c in ("telegram", "email") if cfg["notify"].get(c, {}).get("enabled")]
    return external or ["file"]


def _code(key: str) -> str:
    parts = key.split("|")
    return parts[1] if len(parts) > 1 else ""


def _prefix(key: str) -> str:
    """Ключ без «корзины» срока: «цель|TLS_EXPIRING|7» → «цель|TLS_EXPIRING»."""
    return "|".join(key.split("|")[:2])


def _family(code: str) -> int | None:
    """Все виды сбоя (нет DNS, порт закрыт, TLS, 502, зависание, сломанное перенаправление) —
    одна авария цели: смена вида сбоя не даёт ни «новой проблемы», ни «восстановлено»."""
    return 0 if code in OUTAGE_CODES and code != "CHECK_CRASH" else None


def fallback_path(path: Path) -> Path:
    return path.with_name(path.stem + ".fallback.json")


def _read(path: Path, attempts: int = 4) -> dict:
    last: OSError | None = None
    for _ in range(attempts):
        try:
            with path.open(encoding="utf-8-sig") as fh:
                return json.load(fh)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise
        except OSError as exc:  # файл держит другая программа — подождать
            last = exc
            time.sleep(0.5)
    raise StateUnavailable(f"файл состояния занят: {last}")


def load_state(path: Path, *, readonly: bool = False) -> tuple[dict, str | None]:
    """Возвращает (состояние, служебная заметка).

    Повреждённый файл (не JSON) откладывается в сторону (кроме режима readonly).
    Занятый файл — не повреждение: бросается StateUnavailable.
    """
    candidates = []
    note = None
    for candidate in (path, fallback_path(path)):
        if not candidate.exists():
            continue
        try:
            data = _read(candidate)
            if not isinstance(data, dict) or not isinstance(data.get("open", {}), dict):
                raise ValueError("неожиданная структура")
            candidates.append(data)
        except (ValueError, UnicodeDecodeError) as exc:  # JSONDecodeError — подкласс ValueError
            if readonly:
                note = f"Файл состояния {candidate.name} повреждён ({type(exc).__name__})."
                continue
            stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = candidate.with_name(f"{candidate.name}.corrupt-{stamp}")
            try:
                candidate.replace(backup)
                where = f"сохранён как {backup.name}"
            except OSError:
                where = "отложить не удалось"
            note = (f"Файл состояния {candidate.name} был повреждён ({type(exc).__name__}) и начат заново ({where}). "
                    "Возможны повторные оповещения об уже известных проблемах.")
    if not candidates:
        return {"open": {}, "runs": 0}, note
    state = max(candidates, key=lambda s: s.get("last_run", ""))
    state.setdefault("open", {})
    return state, note


def save_state(path: Path, state: dict, attempts: int = 6) -> str:
    """Атомарная запись с fsync и повторами. Если основной файл долго занят — запасной файл.

    Возвращает "primary" или "fallback".
    """
    def write_atomic(target: Path) -> None:
        fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            for attempt in range(attempts):
                try:
                    os.replace(tmp_name, target)
                    return
                except PermissionError:
                    if attempt == attempts - 1:
                        raise
                    time.sleep(0.5)
        finally:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)

    try:
        write_atomic(path)
    except PermissionError:
        write_atomic(fallback_path(path))
        return "fallback"
    try:
        fallback_path(path).unlink(missing_ok=True)
    except OSError:
        pass
    return "primary"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: процесс жив, но чужой
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class RunLock:
    """Замок: не даёт двум запускам одновременно работать с одним ресурсом.

    Ждёт освобождения до wait_sec. Замок брошен, если его процесс не жив или он старше stale_sec.
    """

    def __init__(self, path: Path, *, wait_sec: float = 180, stale_sec: float = 1800):
        self.path = path
        self.wait_sec = wait_sec
        self.stale_sec = stale_sec
        self.acquired = False

    def _stale(self) -> bool:
        try:
            content = self.path.read_text(encoding="utf-8").split()
            pid = int(content[0]) if content else 0
            age = time.time() - self.path.stat().st_mtime
        except (OSError, ValueError):
            return True
        return age > self.stale_sec or not _pid_alive(pid)

    def __enter__(self):
        deadline = time.monotonic() + self.wait_sec
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(f"{os.getpid()} {dt.datetime.now().isoformat()}")
                self.acquired = True
                return self
            except FileExistsError:
                if self._stale():
                    try:
                        self.path.unlink()
                        continue
                    except OSError:
                        pass  # удалить не дают — ждём, как обычный занятый замок
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"уже выполняется другой запуск (замок {self.path.name})")
                time.sleep(1)

    def __exit__(self, *exc):
        if self.acquired:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass  # удалить не дали — следующий запуск увидит, что процесс не жив
        return False


def _migrate(record: dict, chans: list[str]) -> dict:
    """Старый формат (одна отметка last_notified) → отметки по каналам."""
    if "notified" not in record:
        last = record.get("last_notified")
        record = {k: v for k, v in record.items() if k != "last_notified"}
        record["notified"] = {ch: {"at": last, "severity": record.get("severity", "warning")} for ch in chans} if last else {}
    return record


def decide(state: dict, run: dict, cfg: dict, now: dt.datetime) -> tuple[list[dict], dict]:
    """Вычисляет события для оповещения и новое состояние (отметки «сообщено» ещё не ставятся)."""
    renotify = cfg["renotify_hours"]
    chans = channels(cfg)
    current = {i["key"]: i for r in run["results"] for i in r["issues"]}
    current_prefixes = {_prefix(k) for k in current}
    stop_layer: dict[str, float] = {}
    current_codes: dict[str, set] = {}
    for i in current.values():
        current_codes.setdefault(i["target"], set()).add(i["code"])
        if i["code"] in STOP_CODES:
            layer = LAYERS.get(i["code"], 3)
            stop_layer[i["target"]] = min(layer, stop_layer.get(i["target"], layer))
    old_open = {k: _migrate(v, chans) for k, v in state.get("open", {}).items()}

    # Продолжение аварии в том же семействе: «502» сменилось «зависанием» и т.п.
    inherited: dict[str, str] = {}
    unmatched = {k: v for k, v in old_open.items() if k not in current}
    for key, issue in current.items():
        if key in old_open:
            continue
        fam = _family(issue["code"])
        if fam is None:
            continue
        for old_key, rec in unmatched.items():
            if old_key not in inherited.values() and rec.get("target") == issue["target"] \
                    and _family(rec.get("code") or _code(old_key)) == fam:
                inherited[key] = old_key
                break

    events: list[dict] = []
    new_open: dict = {}
    for key, issue in current.items():
        prev = old_open.get(key) or old_open.get(inherited.get(key, ""))
        record = {
            "first_seen": prev["first_seen"] if prev else now.isoformat(),
            "notified": dict(prev["notified"]) if prev else {},
            "severity": issue["severity"],
            "target": issue["target"],
            "code": issue["code"],
            "title": issue["title"],
        }
        if SEVERITY_ORDER[issue["severity"]] >= SEVERITY_ORDER[NOTIFY_MIN]:
            by_reason: dict[str, list[str]] = {}
            for ch in chans:
                mark = record["notified"].get(ch)
                if not mark:
                    reason = "new"
                elif SEVERITY_ORDER[issue["severity"]] > SEVERITY_ORDER.get(mark.get("severity", "ok"), 0):
                    reason = "escalated"
                elif now - dt.datetime.fromisoformat(mark["at"]) >= dt.timedelta(hours=renotify.get(issue["severity"], 24)):
                    reason = "reminder"
                else:
                    continue
                by_reason.setdefault(reason, []).append(ch)
            for reason, chs in by_reason.items():
                events.append({"type": reason, "key": key, "issue": issue, "first_seen": record["first_seen"],
                               "channels": chs})
        new_open[key] = record

    consumed = set(inherited.values())
    checked = {r.get("name") for r in run["results"]}
    for key, prev in old_open.items():
        if key in current or key in consumed:
            continue
        target = prev.get("target", key.split("|")[0])
        if target not in checked:
            continue  # цель снята с наблюдения — это не восстановление
        code = prev.get("code") or _code(key)
        if _prefix(key) in current_prefixes:
            continue  # сменилась «корзина» срока сертификата — это не восстановление
        if any(code in SUPERSEDES.get(c, set()) for c in current_codes.get(target, set())):
            continue  # например, «скоро истечёт» сменилось на «истёк»
        if target in stop_layer and LAYERS.get(code, 4) > stop_layer[target]:
            new_open[key] = {**prev, "code": code}  # проверка до этого уровня не дошла — переносим как есть
            continue
        to_tell = [ch for ch in prev.get("notified", {}) if ch in chans]
        if to_tell:
            new_open[key] = {**prev, "code": code, "resolving": True}
            events.append({"type": "resolved", "key": key,
                           "issue": {"key": key, "target": target, "title": prev["title"], "severity": "ok"},
                           "first_seen": prev["first_seen"], "channels": to_tell})

    notes = []
    for note in state.get("pending_notes", []):
        if isinstance(note, str):  # старый формат
            note = {"text": note, "channels": list(chans)}
        note = {"text": note["text"], "channels": [c for c in note.get("channels", []) if c in chans]}
        if note["channels"]:
            notes.append(note)
    new_state = {"open": new_open, "runs": state.get("runs", 0) + 1, "last_run": now.isoformat(),
                 "pending_notes": notes}
    return events, new_state


def commit(new_state: dict, events: list[dict], now: dt.datetime, delivered: set[str] | bool) -> dict:
    """Ставит отметки «сообщено» только для каналов, которые приняли сообщение."""
    if delivered is True:
        delivered = {ch for ev in events for ch in ev["channels"]} | {"file", "telegram", "email"}
    elif delivered is False:
        delivered = set()
    for ev in events:
        record = new_state["open"].get(ev["key"])
        if not record:
            continue
        for ch in ev["channels"]:
            if ch not in delivered:
                continue
            if ev["type"] == "resolved":
                record["notified"].pop(ch, None)
            else:
                record["notified"][ch] = {"at": now.isoformat(), "severity": ev["issue"]["severity"]}
    for key in [k for k, r in new_state["open"].items() if r.get("resolving") and not r.get("notified")]:
        new_state["open"].pop(key)
    kept = []
    for note in new_state.get("pending_notes", []):
        rest = [c for c in note["channels"] if c not in delivered]
        if rest:
            kept.append({"text": note["text"], "channels": rest})
    new_state["pending_notes"] = kept
    return new_state
