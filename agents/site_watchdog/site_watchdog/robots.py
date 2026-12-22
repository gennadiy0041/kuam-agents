"""Разбор robots.txt по RFC 9309.

Стандартный urllib.robotparser применяет правила по первому совпадению и не понимает
шаблоны «*» и «$». Здесь: побеждает самое длинное совпадение, при равенстве — Allow;
поддерживаются «*», «$», Crawl-delay; сравнение идёт по закодированной форме пути.
"""

from __future__ import annotations

import re
from urllib.parse import quote, unquote


def _encode(path: str) -> str:
    # Нормализуем percent-encoding: раскодировать и закодировать заново одинаково для пути и правила
    return quote(unquote(path), safe="/%:@!$&'()*+,;=-._~?")


def _to_regex(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = "".join(".*" if ch == "*" else re.escape(ch) for ch in _encode(body).replace("%2A", "*"))
    return re.compile(regex + ("$" if anchored else ""))


class RobotsRules:
    def __init__(self, text: str = "", agent: str = "*", *, disallow_all: bool = False):
        self.disallow_all = disallow_all
        self.crawl_delay: float | None = None
        self.rules: list[tuple[bool, str, re.Pattern]] = []
        if text and not disallow_all:
            self._parse(text, agent.lower())

    def _parse(self, text: str, agent: str) -> None:
        text = text.lstrip("﻿")  # robots.txt, сохранённый Блокнотом с BOM
        groups: list[dict] = []
        current: dict | None = None
        last_was_agent = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (part.strip() for part in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if current is None or not last_was_agent:
                    current = {"agents": set(), "rules": [], "delay": None}
                    groups.append(current)
                if value:  # пустой User-agent не относится ни к кому
                    current["agents"].add(value.lower())
                last_was_agent = True
                continue
            last_was_agent = False
            if current is None:
                continue
            if key in ("allow", "disallow"):
                current["rules"].append((key == "allow", value))
            elif key == "crawl-delay":
                try:
                    current["delay"] = float(value)
                except ValueError:
                    pass
        token = agent.split("/")[0]
        chosen = [g for g in groups if token in g["agents"]]  # точное совпадение product token (RFC 9309)
        if not chosen:
            chosen = [g for g in groups if "*" in g["agents"]]
        for group in chosen:
            for allow, pattern in group["rules"]:
                if pattern:  # пустой Disallow ничего не запрещает
                    self.rules.append((allow, pattern, _to_regex(pattern)))
            if group["delay"] is not None:
                self.crawl_delay = max(self.crawl_delay or 0, group["delay"])

    def allowed(self, path_and_query: str) -> bool:
        if self.disallow_all:
            return False
        if path_and_query.split("?", 1)[0] == "/robots.txt":
            return True
        target = _encode(path_and_query or "/")
        best: tuple[int, bool] | None = None
        for allow, pattern, regex in self.rules:
            if regex.match(target):
                length = len(pattern)
                if best is None or length > best[0] or (length == best[0] and allow):
                    best = (length, allow)
        return True if best is None else best[1]
