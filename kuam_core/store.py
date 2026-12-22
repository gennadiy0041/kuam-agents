"""Хранилище: запуски, черновики на утверждение и журнал действий. Один файл SQLite на сервере вуза."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

KZ = dt.timezone(dt.timedelta(hours=5))          # единое время Казахстана с 01.03.2024
GENESIS = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
  id TEXT PRIMARY KEY, agent TEXT NOT NULL, status TEXT NOT NULL, user TEXT NOT NULL,
  started TEXT NOT NULL, finished TEXT, demo INTEGER NOT NULL, error TEXT, summary TEXT,
  inputs TEXT NOT NULL, params TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS runs_agent ON runs(agent, started DESC);
CREATE TABLE IF NOT EXISTS drafts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, agent TEXT NOT NULL,
  kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, addressee TEXT NOT NULL, basis TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', final_body TEXT, comment TEXT, user TEXT, decided TEXT);
CREATE INDEX IF NOT EXISTS drafts_run ON drafts(run_id);
CREATE TABLE IF NOT EXISTS journal(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, user TEXT NOT NULL, event TEXT NOT NULL,
  agent TEXT NOT NULL, run_id TEXT NOT NULL, data TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wrong(
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, finding INTEGER NOT NULL, agent TEXT NOT NULL,
  user TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(run_id, finding));
CREATE TABLE IF NOT EXISTS watch(agent TEXT PRIMARY KEY, signature TEXT NOT NULL, last_run TEXT NOT NULL);
"""


def now() -> dt.datetime:
    return dt.datetime.now(KZ)


def stamp() -> str:
    return now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    # ---------- журнал ----------
    def log(self, event: str, user: str, agent: str = "", run_id: str = "", data: dict | None = None) -> None:
        """Добавить запись. Каждая запись содержит хеш предыдущей: правку задним числом видно при проверке."""
        payload = json.dumps(data or {}, ensure_ascii=False, sort_keys=True)
        with self._lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute("SELECT hash FROM journal ORDER BY id DESC LIMIT 1").fetchone()
            prev, at = (last["hash"] if last else GENESIS), stamp()
            db.execute("INSERT INTO journal(at,user,event,agent,run_id,data,prev,hash) VALUES(?,?,?,?,?,?,?,?)",
                       (at, user, event, agent, run_id, payload, prev,
                        _digest(prev, at, user, event, agent, run_id, payload)))

    def journal(self, limit: int = 200, agent: str = "") -> list[dict]:
        query = "SELECT * FROM journal" + (" WHERE agent=?" if agent else "") + " ORDER BY id DESC LIMIT ?"
        with self._db() as db:
            rows = db.execute(query, (agent, limit) if agent else (limit,)).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def verify_journal(self) -> int | None:
        """None — цепочка цела, иначе номер первой повреждённой записи."""
        prev = GENESIS
        with self._db() as db:
            for r in db.execute("SELECT * FROM journal ORDER BY id"):
                expected = _digest(prev, r["at"], r["user"], r["event"], r["agent"], r["run_id"], r["data"])
                if r["prev"] != prev or r["hash"] != expected:
                    return r["id"]
                prev = r["hash"]
        return None

    def last_entry(self) -> tuple[int, str] | None:
        with self._db() as db:
            row = db.execute("SELECT id,hash FROM journal ORDER BY id DESC LIMIT 1").fetchone()
        return (row["id"], row["hash"]) if row else None

    def entry_hash(self, number: int) -> str | None:
        with self._db() as db:
            row = db.execute("SELECT hash FROM journal WHERE id=?", (number,)).fetchone()
        return row["hash"] if row else None

    # ---------- запуски ----------
    def add_run(self, run_id: str, agent: str, user: str, demo: bool, inputs: dict, params: dict) -> None:
        with self._db() as db:
            db.execute("INSERT INTO runs(id,agent,status,user,started,demo,inputs,params) VALUES(?,?,?,?,?,?,?,?)",
                       (run_id, agent, "running", user, stamp(), int(demo),
                        json.dumps(inputs, ensure_ascii=False), json.dumps(params, ensure_ascii=False)))

    def finish_run(self, run_id: str, status: str, summary: str = "", error: str = "") -> None:
        with self._db() as db:
            db.execute("UPDATE runs SET status=?, finished=?, summary=?, error=? WHERE id=?",
                       (status, stamp(), summary, error, run_id))

    def run(self, run_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return _run(row) if row else None

    def runs(self, agent: str = "", limit: int = 20) -> list[dict]:
        query = "SELECT * FROM runs" + (" WHERE agent=?" if agent else "") + " ORDER BY started DESC, rowid DESC LIMIT ?"
        with self._db() as db:
            rows = db.execute(query, (agent, limit) if agent else (limit,)).fetchall()
        return [_run(r) for r in rows]

    def fail_unfinished(self) -> int:
        """После перезапуска сервера незавершённые запуски помечаются прерванными."""
        with self._db() as db:
            return db.execute("UPDATE runs SET status='failed', finished=?, error=? WHERE status='running'",
                              (stamp(), "Запуск прерван перезагрузкой сервера. Запустите агента ещё раз.")).rowcount

    def old_runs(self, before: str) -> list[str]:
        with self._db() as db:
            return [r["id"] for r in db.execute("SELECT id FROM runs WHERE started<? AND status<>'running'", (before,))]

    def delete_run(self, run_id: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM runs WHERE id=?", (run_id,))

    # ---------- черновики ----------
    def add_drafts(self, run_id: str, agent: str, drafts: list[dict]) -> None:
        with self._db() as db:
            db.executemany("INSERT INTO drafts(run_id,agent,kind,title,body,addressee,basis) VALUES(?,?,?,?,?,?,?)",
                           [(run_id, agent, d["kind"], d["title"], d["body"], d["addressee"], d["basis"]) for d in drafts])

    def drafts(self, run_id: str = "", status: str = "", limit: int = 500) -> list[dict]:
        where, args = [], []
        for column, value in (("run_id", run_id), ("status", status)):
            if value:
                where.append(f"{column}=?")
                args.append(value)
        query = "SELECT * FROM drafts" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id LIMIT ?"
        with self._db() as db:
            return [dict(r) for r in db.execute(query, (*args, limit)).fetchall()]

    def draft(self, draft_id: int) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
        return dict(row) if row else None

    def decide(self, draft_id: int, approve: bool, user: str, body: str = "", comment: str = "") -> dict | None:
        """Решение принимается один раз. None — черновика нет или решение уже принято."""
        with self._db() as db:
            changed = db.execute(
                "UPDATE drafts SET status=?, final_body=CASE WHEN ?<>'' THEN ? ELSE body END, comment=?, user=?, decided=? "
                "WHERE id=? AND status='pending'",
                ("approved" if approve else "rejected", body, body, comment, user, stamp(), draft_id)).rowcount
            row = db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
        return dict(row) if changed and row else None

    def pending_counts(self) -> dict[str, int]:
        with self._db() as db:
            rows = db.execute("SELECT agent, COUNT(*) n FROM drafts WHERE status='pending' GROUP BY agent").fetchall()
        return {r["agent"]: r["n"] for r in rows}

    # ---------- отметки «замечание неверно» ----------
    def mark_wrong(self, run_id: str, finding: int, agent: str, user: str, wrong: bool) -> None:
        with self._db() as db:
            if wrong:
                db.execute("INSERT OR IGNORE INTO wrong(run_id,finding,agent,user,at) VALUES(?,?,?,?,?)",
                           (run_id, finding, agent, user, stamp()))
            else:
                db.execute("DELETE FROM wrong WHERE run_id=? AND finding=?", (run_id, finding))

    def wrong(self, run_id: str) -> set[int]:
        with self._db() as db:
            return {r["finding"] for r in db.execute("SELECT finding FROM wrong WHERE run_id=?", (run_id,))}

    def wrong_count(self, agent: str) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) n FROM wrong WHERE agent=?", (agent,)).fetchone()["n"]

    # ---------- наблюдение за папками ----------
    def watch_state(self, agent: str) -> tuple[str, str]:
        with self._db() as db:
            row = db.execute("SELECT signature,last_run FROM watch WHERE agent=?", (agent,)).fetchone()
        return (row["signature"], row["last_run"]) if row else ("", "")

    def set_watch_state(self, agent: str, signature: str) -> None:
        with self._db() as db:
            db.execute("INSERT INTO watch(agent,signature,last_run) VALUES(?,?,?) "
                       "ON CONFLICT(agent) DO UPDATE SET signature=excluded.signature, last_run=excluded.last_run",
                       (agent, signature, stamp()))


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _run(row) -> dict:
    data = dict(row)
    data["inputs"], data["params"] = json.loads(data["inputs"]), json.loads(data["params"])
    data["demo"] = bool(data["demo"])
    return data
