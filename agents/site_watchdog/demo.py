"""Вымышленные сайты для показа. Запросов в интернет нет, адреса — в зарезервированной зоне .example."""

from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path
from urllib.parse import urlsplit

from .site_watchdog.net import VERIFY_EXPIRED, HttpHop, HttpResult, TlsResult

NOW = dt.datetime(2026, 11, 16, 4, 0, tzinfo=dt.timezone.utc)
# название, адрес, важность, ответственный, дней до конца сертификата, код ответа, миллисекунд
SITES = [
    ("Основной сайт", "https://university.example/", "высокая", "IT-отдел", 64, 200, 840),
    ("Приёмная комиссия", "https://apply.university.example/", "высокая", "IT-отдел", 0, None, None),
    ("Электронный журнал", "https://journal.university.example/", "высокая", "Поддержка АИС", 41, 502, 310),
    ("Библиотека", "https://library.university.example/", "обычная", "Библиотека", 6, 200, 1200),
    ("Онлайн-курсы", "https://courses.university.example/", "обычная", "Центр онлайн-обучения", 57, 200, 9400),
    ("Почта сотрудников", "https://mail.university.example/", "высокая", "IT-отдел", 38, 200, 620),
    ("Научный журнал", "https://vestnik.university.example/", "обычная", "Отдел науки", 72, 200, 980),
    ("Анкеты студентов", "http://survey.university.example/", "обычная", "Отдел качества", None, 200, 450),
]

FIXED_SINCE = {"Почта сотрудников"}       # час назад не отвечала, сейчас работает


def targets(folder: Path) -> Path:
    path = folder / "Адреса для проверки.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(["Название", "Адрес", "Важность", "Ответственный"])
        writer.writerows(site[:4] for site in SITES)
    return path


def network(now: dt.datetime):
    """Пара функций вместо настоящей сети."""
    sites = {urlsplit(s[1]).hostname: s for s in SITES}
    earlier = now < NOW

    def probe(host, port, **_):
        days = sites[host][4]
        until = NOW + dt.timedelta(days=days) - dt.timedelta(hours=9)
        cert = {"subject": {"CN": host}, "issuer": {"O": "Let's Encrypt", "CN": "R11"}, "san": [host],
                "not_before": until - dt.timedelta(days=90), "not_after": until}
        result = TlsResult(host, port, ["192.0.2.10"], verified=until > now, protocol="TLSv1.3", cert=cert)
        if earlier and sites[host][0] in FIXED_SINCE:
            result.connect_error, result.verified, result.cert = "нет ответа за 10 с", False, None
        elif not result.verified:
            result.verify_code, result.verify_message = VERIFY_EXPIRED, "certificate has expired"
        return result

    def get(url, **_):
        _, _, _, _, _, status, ms = sites[urlsplit(url).hostname]
        body = b"<html><head><title>Demo</title></head><body>" + b"<p>Demo page.</p>" * 40 + b"</body></html>"
        return HttpResult([HttpHop(url, status, elapsed_ms=ms, server="nginx")], url, status, body, True,
                          "text/html; charset=utf-8", ms)

    return probe, get
