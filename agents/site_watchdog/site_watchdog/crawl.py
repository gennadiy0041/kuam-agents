"""Вежливый обход публичных страниц сайта и сбор проверяемых фактов.

Правила обхода: только одна площадка (хост и схема), только проверенный HTTPS
(или HTTP, если сайт так опубликован); robots.txt по RFC 9309 (недоступный robots.txt —
запрет обхода); каждое перенаправление проверяется теми же правилами до запроса;
пауза между запросами (не меньше Crawl-delay); лимит на число запросов. Документы
(PDF, DOCX и любые ответы не-HTML) не скачиваются — только учитываются.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from collections import Counter, defaultdict
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlsplit

from . import USER_AGENT
from .net import encode_url, endpoint, fetch
from .robots import RobotsRules

BLOCK_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "tr", "br", "section",
              "article", "header", "footer", "nav", "ul", "ol", "table", "dd", "dt", "blockquote", "form",
              "main", "aside"}
SKIP_TAGS = {"script", "style", "noscript", "template", "svg"}

MONTHS = {
    # русские (родительный падеж)
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
    # казахские
    "қаңтар": 1, "ақпан": 2, "наурыз": 3, "сәуір": 4, "мамыр": 5, "маусым": 6, "шілде": 7, "тамыз": 8,
    "қыркүйек": 9, "қазан": 10, "қараша": 11, "желтоқсан": 12,
}
RE_DMY = re.compile(r"(?<![\d.])(0?[1-9]|[12]\d|3[01])\.(0?[1-9]|1[0-2])\.((?:19|20)\d{2})(?!\d)")
RE_YMD = re.compile(r"(?<!\d)((?:19|20)\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?!\d)")
RE_WORD = re.compile(r"(?<!\d)(0?[1-9]|[12]\d|3[01])\s+(" + "|".join(MONTHS) + r")[а-яәіңғүұқөһ]*\s+((?:19|20)\d{2})",
                     re.IGNORECASE)
RE_KZ = re.compile(r"((?:19|20)\d{2})\s+жыл[а-яәіңғүұқөһ]*\s+(0?[1-9]|[12]\d|3[01])\s+(" + "|".join(MONTHS) + r")",
                   re.IGNORECASE)
RE_COPY = re.compile(r"©\s*((?:19|20)\d{2})(?:\s*[-–—]\s*((?:19|20)\d{2}))?")
RE_NUMBER = re.compile(r"\d[\d\s ]{0,8}(?:[.,]\d+)?\s*(?:%|\+)?")
NUMBER_KEYWORDS = ["студент", "обучающ", "контингент", "трудоустр", "преподавател", "ППС", "выпускник"]
RE_IP_HOST = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.h1: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.blocks: list[str] = []
        self._buf: list[str] = []
        self._skip = 0
        self._in_title = False
        self._in_h1 = False
        self._h1_buf: list[str] = []
        self._link_href: str | None = None
        self._link_text: list[str] = []

    def _flush(self):
        text = " ".join("".join(self._buf).split())
        if text:
            self.blocks.append(text)
        self._buf = []

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self._skip += 1
            return
        if tag == "title":
            self._in_title = True
        if tag == "h1":
            self._in_h1, self._h1_buf = True, []
        if tag == "a":
            href = dict(attrs).get("href")
            self._link_href, self._link_text = href, []
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if tag == "title":
            self._in_title = False
        if tag == "h1" and self._in_h1:
            self._in_h1 = False
            text = " ".join("".join(self._h1_buf).split())
            if text:
                self.h1.append(text)
        if tag == "a" and self._link_href is not None:
            self.links.append((self._link_href, " ".join("".join(self._link_text).split())))
            self._link_href = None
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title += data
            return
        if self._in_h1:
            self._h1_buf.append(data)
        if self._link_href is not None:
            self._link_text.append(data)
        self._buf.append(data)

    def close(self):
        super().close()
        self._flush()


def extract_dates(text: str) -> list[dt.date]:
    found = []
    for m in RE_DMY.finditer(text):
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        found.append((y, mo, d))
    for m in RE_YMD.finditer(text):
        found.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    for m in RE_WORD.finditer(text):
        month_word = m.group(2).lower()
        month = next((v for k, v in MONTHS.items() if month_word.startswith(k)), None)
        if month:
            found.append((int(m.group(3)), month, int(m.group(1))))
    for m in RE_KZ.finditer(text):
        month = MONTHS.get(m.group(3).lower())
        if month:
            found.append((int(m.group(1)), month, int(m.group(2))))
    out = []
    for y, mo, d in found:
        try:
            out.append(dt.date(y, mo, d))
        except ValueError:
            continue
    return out


def _decode(body: bytes, content_type: str | None) -> str:
    charset = None
    if content_type and "charset=" in content_type.lower():
        charset = content_type.lower().split("charset=")[-1].split(";")[0].strip()
    if not charset:
        head = body[:2048].decode("ascii", errors="ignore").lower()
        m = re.search(r"charset=[\"']?([\w-]+)", head)
        charset = m.group(1) if m else "utf-8"
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _norm(url: str) -> str:
    """Канонический ASCII-вид URL без фрагмента. Бросает ValueError для некорректного адреса."""
    url, _ = urldefrag(url)
    encoded = encode_url(url)
    parts = urlsplit(encoded)
    path = parts.path or "/"
    return f"{parts.scheme}://{parts.netloc.lower()}{path}" + (f"?{parts.query}" if parts.query else "")


def _path_query(url: str) -> str:
    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _snippet(text: str, idx: int, width: int = 90) -> str:
    start, end = max(0, idx - width), min(len(text), idx + width)
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


def _load_robots(base: str, *, resolve_map, timeout, ca_file) -> tuple[RobotsRules, str, bool]:
    """Возвращает (правила, пояснение, можно ли обходить) по правилам RFC 9309."""
    res = fetch(base + "/robots.txt", resolve_map=resolve_map, timeout=timeout, ca_file=ca_file,
                max_redirects=5, read_types=None, max_body=512 * 1024)
    status = res.final_status
    first = res.hops[0] if res.hops else None
    if first and first.error_kind in ("tls", "dns", "connect", "timeout") and len(res.hops) == 1:
        return RobotsRules(disallow_all=True), f"сайт недоступен: {res.error}", False
    if status == 200:
        return RobotsRules(_decode(res.body, res.content_type), USER_AGENT), "robots.txt учтён", True
    if status is not None and 400 <= status < 500:
        return RobotsRules(), f"robots.txt отсутствует (ответ {status}) — ограничений нет", True
    reason = f"ответ {status}" if status else (res.error or "нет ответа")
    return (RobotsRules(disallow_all=True),
            f"robots.txt недоступен ({reason}) — по RFC 9309 это запрет обхода", False)


def crawl_site(start_url: str, cfg: dict, *, today: dt.date, ca_file: str | None = None,
               resolve_map: dict | None = None) -> dict:
    ccfg = cfg["crawl"]
    max_requests = ccfg["max_pages"]
    skip_ext = tuple(ccfg["skip_extensions"])
    max_body = ccfg.get("max_body_kb", 768) * 1024
    timeout = cfg["read_timeout_sec"]
    started = dt.datetime.now(dt.timezone.utc)

    def empty(error: dict, robots_note: str = "не запрашивался") -> dict:
        return {"site": urlsplit(start_url).hostname, "start_url": start_url, "crawled_at": started.isoformat(),
                "today": today.isoformat(), "robots": robots_note, "pages_ok": 0, "pages_failed": 0,
                "requests_made": 0, "limit_reached": False, "not_crawled_left_in_queue": 0,
                "disallowed_by_robots": 0, "bad_links_skipped": 0, "start_error": error,
                "latest_date_on_site": None, "latest_date_url": None, "copyright_years_in_footer": [],
                "broken_links": [], "insecure_links": [], "documents_linked": {}, "document_samples": [],
                "other_hosts_linked": {}, "thin_pages": [], "number_mentions": [], "checklist": [], "pages": []}

    try:
        start = _norm(start_url)
    except ValueError as exc:
        return empty({"url": start_url, "status": None, "error": f"некорректный адрес: {exc}"})
    root = urlsplit(start)
    host, scheme = root.hostname, root.scheme
    origin = endpoint(start)  # граница сайта: схема + хост + порт
    base = f"{root.scheme}://{root.netloc}"

    robots, robots_note, crawl_allowed = _load_robots(base, resolve_map=resolve_map, timeout=timeout, ca_file=ca_file)
    if not crawl_allowed:
        return empty({"url": start, "status": None, "error": robots_note}, robots_note)
    delay = max(ccfg["delay_sec"], robots.crawl_delay or 0)
    budget_sec = ccfg.get("max_minutes", 20) * 60
    if delay > budget_sec:
        note = (f"Crawl-delay {delay:g} с больше бюджета обхода ({budget_sec // 60:g} мин) — "
                "сайт не обходится, чтобы не нарушать просьбу владельца")
        return empty({"url": start, "status": None, "error": note}, robots_note + "; " + note)
    if delay * max_requests > budget_sec:
        max_requests = max(1, int(budget_sec // delay))
        robots_note += f", пауза {delay:g} с (Crawl-delay) — обход сокращён до {max_requests} запросов"
    elif robots.crawl_delay:
        robots_note += f", пауза {delay:g} с (Crawl-delay)"
    deadline = time.monotonic() + budget_sec
    time_limited = False

    blocked_counts: Counter = Counter()
    docs: dict[str, set] = defaultdict(set)

    def allow(url: str) -> str | None:
        """Проверка каждого перехода по перенаправлению — до отправки запроса."""
        parts = urlsplit(url)
        if parts.hostname != host or endpoint(url)[2] != origin[2]:
            return "other_host"
        if parts.scheme != scheme:
            return "scheme"
        if parts.path.lower().endswith(skip_ext):
            return "document"
        if not robots.allowed(_path_query(url)):
            return "robots"
        return None

    queue = [start]
    queued = {start}
    processed: set[str] = set()
    raw_pages: list[dict] = []
    referrers: dict[str, set] = defaultdict(set)
    failed: list[dict] = []
    other_hosts: Counter = Counter()
    insecure: dict[str, set] = defaultdict(set)
    disallowed = 0
    bad_links = 0
    requests_made = 0
    start_error = None

    while queue and requests_made < max_requests:
        if time.monotonic() >= deadline:
            time_limited = True
            break
        url = queue.pop(0)
        if not robots.allowed(_path_query(url)):
            disallowed += 1
            continue
        if requests_made:  # пауза перед каждым запросом, кроме первого (robots.txt уже запрошен)
            wait = min(delay, deadline - time.monotonic())
            if wait < delay:
                time_limited = True
                queue.insert(0, url)
                break
            time.sleep(wait)
        res = fetch(url, resolve_map=resolve_map, timeout=timeout, ca_file=ca_file, max_body=max_body,
                    allow=allow, read_types=("html",), hop_delay=delay,
                    max_redirects=max(0, min(10, max_requests - requests_made - 1)))
        requests_made += len(res.hops)
        if res.blocked_url:
            reason = res.blocked_reason
            blocked_counts[reason] += 1
            if reason == "robots":
                disallowed += 1
            elif reason == "document":
                ext = urlsplit(res.blocked_url).path.rsplit(".", 1)[-1].lower()
                docs[ext].add(res.blocked_url)
            elif url == start and reason in ("other_host", "scheme"):
                start_error = {"url": start, "status": res.hops[-1].status,
                               "error": f"стартовый адрес перенаправляет на {res.blocked_url} — это другой сайт; "
                                        "укажите в config.json итоговый адрес"}
            continue
        if res.downgraded_to:
            info = {"url": url, "status": res.hops[-1].status, "error": res.error,
                    "referrers": sorted(referrers.get(url, []))[:3]}
            failed.append(info)
            if url == start and start_error is None:
                start_error = info
            continue
        if res.error or res.final_status is None or res.final_status >= 400:
            info = {"url": url, "status": res.final_status, "error": res.error,
                    "referrers": sorted(referrers.get(url, []))[:3]}
            failed.append(info)
            if url == start and start_error is None:
                start_error = info
            continue
        try:
            final = _norm(res.final_url or url)  # единый канон: без порта по умолчанию, «/» вместо пустого пути
        except ValueError:
            final = url
        queued.add(final)
        if final in processed:
            continue  # перенаправление на уже обработанную страницу — не дублировать
        processed.add(final)
        ctype = (res.content_type or "").lower()
        if "html" not in ctype:
            kind = ctype.split(";")[0].strip() or "неизвестный тип"
            docs[kind].add(final)  # тело не читалось
            continue
        parser = _PageParser()
        try:
            parser.feed(_decode(res.body, res.content_type))
            parser.close()
        except Exception:  # noqa: BLE001 — кривой HTML не должен ронять обход
            pass
        raw_pages.append({"url": final, "status": res.final_status, "title": " ".join(parser.title.split())[:200],
                          "h1": parser.h1[:2], "blocks": parser.blocks})
        for href, _text in parser.links:
            if not href or href.strip().lower().startswith(("mailto:", "tel:", "javascript:", "#", "data:")):
                continue
            try:
                absolute = _norm(urljoin(final, href.strip()))
            except ValueError:
                bad_links += 1
                continue
            parts = urlsplit(absolute)
            if parts.scheme not in ("http", "https"):
                continue
            link_host = (parts.hostname or "").lower()
            if parts.scheme == "http" or RE_IP_HOST.match(link_host):
                insecure[absolute].add(final)
            if link_host != host or endpoint(absolute)[2] != origin[2]:
                other_hosts[link_host] += 1
                continue
            if parts.path.lower().endswith(skip_ext):
                docs[parts.path.rsplit(".", 1)[-1].lower()].add(absolute)
                continue
            if parts.scheme != scheme:
                continue
            referrers[absolute].add(final)
            if absolute not in queued:
                queued.add(absolute)
                queue.append(absolute)

    # Шаблонные блоки (меню, шапка, подвал) — те, что встречаются на многих страницах
    block_freq = Counter(b for p in raw_pages for b in set(p["blocks"]))
    threshold = max(2, -(-len(raw_pages) * 2 // 5))  # не меньше 40% страниц, округление вверх
    boiler = {b for b, n in block_freq.items() if n >= threshold} if len(raw_pages) >= 3 else set()
    pages = []
    for p in raw_pages:
        unique = [b for b in p["blocks"] if b not in boiler]
        full_text = "\n".join(p["blocks"])
        unique_text = "\n".join(unique)
        # даты — только из собственного текста страницы: дата в шапке не делает страницу «свежей»
        dates = [d for d in extract_dates(p["title"] + "\n" + unique_text) if dt.date(2000, 1, 1) <= d <= today]
        pages.append({**p, "unique": unique, "unique_text_len": sum(len(b) for b in unique),
                      "latest_date": max(dates).isoformat() if dates else None, "dates_count": len(dates),
                      "copyright_years": sorted({int(y) for m in RE_COPY.finditer(full_text) for y in m.groups() if y})})

    number_mentions = []
    seen_ctx = set()
    for p in pages:
        text = "\n".join(p["unique"])
        low = text.lower()
        for kw in NUMBER_KEYWORDS:
            pos, hits = 0, 0
            while hits < 4:
                idx = low.find(kw.lower(), pos)
                if idx < 0:
                    break
                pos = idx + len(kw)
                window = text[max(0, idx - 90):idx + 90]
                if not RE_NUMBER.search(window):
                    continue
                ctx = _snippet(text, idx)
                if ctx in seen_ctx:
                    continue
                seen_ctx.add(ctx)
                number_mentions.append({"keyword": kw, "context": ctx, "url": p["url"]})
                hits += 1

    checklist = []
    for item in cfg.get("checklist", []):
        all_kw = [k.lower() for k in item.get("keywords_all", [])]
        any_kw = [k.lower() for k in item.get("keywords_any", [])]
        matches = []
        for p in pages:
            text = p["title"] + "\n" + "\n".join(p["unique"])
            low = text.lower()
            if all(k in low for k in all_kw) and (not any_kw or any(k in low for k in any_kw)):
                first = min((low.find(k) for k in (any_kw or all_kw) if k in low), default=0)
                matches.append({"url": p["url"], "title": p["title"], "latest_date": p["latest_date"],
                                "unique_text_len": p["unique_text_len"], "snippet": _snippet(text, first, 120)})
        matches.sort(key=lambda m: (m["latest_date"] or "", m["unique_text_len"]), reverse=True)
        checklist.append({"id": item["id"], "item": item["item"], "source": item["source"],
                          "pages_found": len(matches), "pages": matches[:6]})

    dated = [p for p in pages if p["latest_date"]]
    latest = max(dated, key=lambda p: p["latest_date"]) if dated else None
    thin = sorted((p for p in pages if p["unique_text_len"] < 300), key=lambda p: p["unique_text_len"])
    return {
        "site": host,
        "start_url": start_url,
        "crawled_at": started.isoformat(),
        "today": today.isoformat(),
        "robots": robots_note,
        "pages_ok": len(pages),
        "pages_failed": len(failed),
        "requests_made": requests_made,
        "limit_reached": bool(queue) and (requests_made >= max_requests or time_limited),
        "time_limit_reached": time_limited,
        "not_crawled_left_in_queue": len(queue),
        "disallowed_by_robots": disallowed,
        "bad_links_skipped": bad_links,
        "redirects_not_followed": dict(blocked_counts),
        "start_error": start_error if not pages else None,
        "latest_date_on_site": latest["latest_date"] if latest else None,
        "latest_date_url": latest["url"] if latest else None,
        "copyright_years_in_footer": sorted({y for p in pages for y in p["copyright_years"]}),
        "broken_links": failed[:30],
        "insecure_links": [{"href": h, "found_on": sorted(src)[:3]} for h, src in list(insecure.items())[:30]],
        "documents_linked": {kind: len(urls) for kind, urls in docs.items()},
        "document_samples": sorted({u for urls in docs.values() for u in urls})[:10],
        "other_hosts_linked": dict(other_hosts.most_common(25)),
        "thin_pages": [{"url": p["url"], "title": p["title"], "unique_text_len": p["unique_text_len"]}
                       for p in thin[:25]],
        "number_mentions": number_mentions[:60],
        "checklist": checklist,
        "pages": [{"url": p["url"], "title": p["title"], "h1": p["h1"], "unique_text_len": p["unique_text_len"],
                   "latest_date": p["latest_date"], "dates_count": p["dates_count"]} for p in pages],
    }
