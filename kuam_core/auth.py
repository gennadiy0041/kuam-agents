"""Вход и права. Учётные записи хранит сам сервер, пароли — только в виде стойких хешей."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote

ITERATIONS = 600_000
SESSION_SECONDS = 8 * 3600
MAX_FAILS, FAIL_WINDOW = 5, 300
MIN_PASSWORD = 10


@dataclass(frozen=True)
class User:
    login: str
    name: str
    admin: bool
    agents: tuple[str, ...]          # какие агенты доступны; ("*",) — все
    confidential: bool = False       # уполномоченный: видит закрытые файлы; администратору это право не даётся само

    def can(self, key: str) -> bool:
        return self.admin or "*" in self.agents or key in self.agents


LOCAL = User("local", "Локальный пользователь", True, ("*",), True)


class Auth:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "users.json"
        self._secret_path = data_dir / "session.key"
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def users(self) -> dict[str, dict]:
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    @property
    def open_mode(self) -> bool:
        """Пока пользователей нет, панель работает без входа, но только на этом компьютере."""
        return not self.users()

    def add(self, login: str, password: str, name: str, admin: bool = False, agents: tuple[str, ...] = (),
            confidential: bool = False) -> None:
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"пароль короче {MIN_PASSWORD} символов")
        users = self.users()
        salt = secrets.token_hex(16)
        users[login] = {"name": name, "admin": admin, "agents": list(agents),
                        "confidential": confidential, "salt": salt, "hash": _hash(password, salt), "version": secrets.token_hex(4)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(users, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, self.path)

    def login(self, login: str, password: str) -> str | None:
        """Вернуть значение cookie или None. После пяти ошибок вход закрыт на пять минут."""
        with self._lock:
            recent = [t for t in self._fails.get(login, []) if time.time() - t < FAIL_WINDOW]
            self._fails[login] = recent
            if len(recent) >= MAX_FAILS:
                return None
        record = self.users().get(login)
        given = _hash(password, record["salt"] if record else "0" * 32)     # одинаковое время для любого логина
        if record and hmac.compare_digest(given, record["hash"]):
            with self._lock:
                self._fails.pop(login, None)
            return self._sign(f"{quote(login, safe='')}|{record['version']}|{int(time.time()) + SESSION_SECONDS}")
        with self._lock:
            self._fails.setdefault(login, []).append(time.time())
        return None

    def user(self, cookie: str | None) -> User | None:
        if self.open_mode:
            return LOCAL
        body, _, signature = (cookie or "").rpartition("|")
        if not body or not hmac.compare_digest(self._sign(body).encode(), f"{body}|{signature}".encode()):
            return None
        login, version, expires = body.rsplit("|", 2)
        login = unquote(login)                     # в cookie допустима только латиница
        record = self.users().get(login)
        if not record or record["version"] != version or int(expires) < time.time():
            return None
        return User(login, record["name"], record["admin"], tuple(record["agents"]),
                    record.get("confidential", False))

    def _sign(self, body: str) -> str:
        return f"{body}|{hmac.new(self._secret(), body.encode(), hashlib.sha256).hexdigest()}"

    def _secret(self) -> bytes:
        if not self._secret_path.exists():
            self._secret_path.parent.mkdir(parents=True, exist_ok=True)
            self._secret_path.write_bytes(secrets.token_bytes(32))
            self._secret_path.chmod(0o600)
        return self._secret_path.read_bytes()


def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ITERATIONS).hex()
