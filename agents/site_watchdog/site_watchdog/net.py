"""Сетевые пробы: DNS, TCP, TLS и HTTP с ручным разбором перенаправлений.

Правила безопасности:
- страницы запрашиваются только через проверенное TLS-соединение; если проверка
  сертификата не прошла, сертификат лишь читается для диагностики;
- перенаправление с HTTPS на HTTP не выполняется (страница не читается открытым текстом);
- каждый переход по перенаправлению может быть запрещён вызывающим (robots.txt, чужой сайт,
  документ) — тогда запрос не отправляется;
- тело ответа читается только для разрешённых типов содержимого.
"""

from __future__ import annotations

import http.client
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from . import USER_AGENT
from .der import DerError, parse_certificate

# Коды ошибок проверки сертификата OpenSSL (X509_V_ERR_*)
VERIFY_NOT_YET_VALID = 9
VERIFY_EXPIRED = 10
VERIFY_SELF_SIGNED = 18
VERIFY_SELF_SIGNED_IN_CHAIN = 19
VERIFY_NO_LOCAL_ISSUER = 20
VERIFY_UNABLE_VERIFY_LEAF = 21
VERIFY_HOSTNAME_MISMATCH = 62

VERIFY_RU = {
    VERIFY_EXPIRED: "сертификат истёк",
    VERIFY_NOT_YET_VALID: "сертификат ещё не действует",
    VERIFY_SELF_SIGNED: "самоподписанный сертификат",
    VERIFY_SELF_SIGNED_IN_CHAIN: "самоподписанный сертификат в цепочке",
    VERIFY_NO_LOCAL_ISSUER: "цепочка не строится (нет промежуточного сертификата или центр не доверен)",
    VERIFY_UNABLE_VERIFY_LEAF: "не удаётся проверить сертификат сайта",
    VERIFY_HOSTNAME_MISMATCH: "сертификат выдан на другое имя",
}

ASCII_SPACE = " \t\r\n"  # strip() без аргумента срезал бы \x85 и \xa0 — байты кириллицы в UTF-8
_SAFE_PATH = "/%:@!$&'()*+,;=-._~"
_SAFE_QUERY = "/%:@!$&'()*+,;=-._~?"


def verify_ru(code: int | None, message: str | None) -> str:
    return VERIFY_RU.get(code, message or "неизвестная ошибка проверки")


def _fix_latin1(text: str) -> str:
    """http.client декодирует заголовки как latin-1; сырые UTF-8 байты в Location возвращаем в Unicode."""
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def encode_url(url: str) -> str:
    """Приводит URL к ASCII: IDNA для имени хоста, percent-encoding для пути и запроса.

    Бросает ValueError для заведомо некорректного адреса (порт вне диапазона, битый IPv6).
    """
    parts = urlsplit(_fix_latin1(url).strip(ASCII_SPACE))
    host = parts.hostname or ""
    port = parts.port  # ValueError при неверном порте
    if host and not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError(f"некорректное имя хоста: {host}") from exc
    scheme = parts.scheme.lower()
    netloc = f"[{host}]" if ":" in host else host
    default_port = {"http": 80, "https": 443}.get(scheme)
    if port is not None and port != default_port:  # канон: порт по умолчанию не пишется
        netloc += f":{port}"
    path = _upper_hex(quote(_fix_latin1(parts.path), safe=_SAFE_PATH)) or ("/" if netloc else "")
    query = _upper_hex(quote(_fix_latin1(parts.query), safe=_SAFE_QUERY))
    return urlunsplit((scheme, netloc, path, query, ""))


def _upper_hex(text: str) -> str:
    """Канон percent-encoding: %d0%be и %D0%BE — один и тот же адрес."""
    return re.sub(r"%[0-9a-fA-F]{2}", lambda m: m.group(0).upper(), text)


def endpoint(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), parts.port or (443 if scheme == "https" else 80)


def endpoint_label(url: str, with_scheme: bool = False) -> str:
    scheme, host, port = endpoint(url)
    default = 443 if scheme == "https" else 80
    label = host if port == default else f"{host}:{port}"
    return f"{scheme}://{label}" if with_scheme else label


@dataclass
class TlsResult:
    host: str
    port: int
    resolved: list[str] = field(default_factory=list)
    dns_error: str | None = None
    connect_error: str | None = None
    handshake_error: str | None = None
    verified: bool = False
    verify_code: int | None = None
    verify_message: str | None = None
    protocol: str | None = None
    cert: dict | None = None
    cert_error: str | None = None
    elapsed_ms: int | None = None


@dataclass
class HttpHop:
    url: str
    status: int | None = None
    location: str | None = None
    error: str | None = None
    error_kind: str | None = None  # dns / connect / timeout / tls / http / url
    elapsed_ms: int | None = None
    server: str | None = None


@dataclass
class HttpResult:
    hops: list[HttpHop] = field(default_factory=list)
    final_url: str | None = None
    final_status: int | None = None
    body: bytes = b""
    body_read: bool = False
    content_type: str | None = None
    total_ms: int | None = None
    error: str | None = None
    too_many_redirects: bool = False
    downgraded_to: str | None = None   # куда вело перенаправление HTTPS → HTTP (не выполнено)
    blocked_url: str | None = None     # куда вело перенаправление, запрещённое вызывающим
    blocked_reason: str | None = None


def _context(ca_file: str | None, verify: bool = True) -> ssl.SSLContext:
    if not verify:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()


def resolve(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


def tcp_reachable(probes: list[str], timeout: float = 5.0) -> bool:
    """Есть ли у самого сторожа связь: хотя бы один опорный узел host:port принимает соединение."""
    for probe in probes:
        host, _, port = probe.rpartition(":")
        try:
            with socket.create_connection((host.strip("[]"), int(port)), timeout=timeout):
                return True
        except (OSError, ValueError):
            continue
    return False


def probe_tls(host: str, port: int = 443, *, connect_host: str | None = None,
              timeout: float = 10.0, ca_file: str | None = None) -> TlsResult:
    """Проверенное TLS-рукопожатие; при ошибке проверки — только чтение сертификата."""
    res = TlsResult(host=host, port=port)
    target = connect_host or host
    try:
        res.resolved = resolve(target, port)
    except (socket.gaierror, UnicodeError) as exc:
        res.dns_error = f"{getattr(exc, 'strerror', None) or exc}"
        return res

    started = time.monotonic()
    der = None
    try:
        with socket.create_connection((target, port), timeout=timeout) as sock:
            with _context(ca_file).wrap_socket(sock, server_hostname=host) as tls:
                res.verified = True
                res.protocol = tls.version()
                der = tls.getpeercert(binary_form=True)
    except ssl.SSLCertVerificationError as exc:
        res.verify_code = exc.verify_code
        res.verify_message = exc.verify_message
    except ssl.SSLError as exc:
        res.handshake_error = f"{exc.reason or exc}"
    except (socket.timeout, TimeoutError):
        res.connect_error = f"нет ответа за {timeout:g} с"
    except ConnectionRefusedError:
        res.connect_error = "соединение отклонено (порт закрыт)"
    except OSError as exc:
        res.connect_error = f"{exc.strerror or exc}"
    res.elapsed_ms = int((time.monotonic() - started) * 1000)

    if der is None and res.verify_code is not None:
        # Только чтение сертификата для диагностики. Данные не запрашиваются.
        try:
            with socket.create_connection((target, port), timeout=timeout) as sock:
                with _context(None, verify=False).wrap_socket(sock, server_hostname=host) as tls:
                    res.protocol = tls.version()
                    der = tls.getpeercert(binary_form=True)
        except (ssl.SSLError, OSError) as exc:
            res.cert_error = f"сертификат не прочитан: {exc}"

    if der:
        try:
            res.cert = parse_certificate(der)
        except (DerError, IndexError, ValueError) as exc:
            res.cert_error = f"сертификат не разобран: {exc}"
    return res


class ConnectTimeout(OSError):
    """Тайм-аут на этапе установки TCP-соединения (в отличие от тайм-аута ответа)."""


def _connect(host: str, port: int, timeout: float) -> socket.socket:
    try:
        return socket.create_connection((host, port), timeout)
    except (socket.timeout, TimeoutError) as exc:
        raise ConnectTimeout("нет ответа при установке соединения") from exc


class _HTTPSConnection(http.client.HTTPSConnection):
    """HTTPS-соединение с возможностью подключиться к другому адресу (как curl --resolve)."""

    def __init__(self, host, port, *, connect_host, context, timeout):
        super().__init__(host, port, timeout=timeout, context=context)
        self._connect_host = connect_host

    def connect(self):
        sock = _connect(self._connect_host or self.host, self.port, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _HTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, *, connect_host, timeout):
        super().__init__(host, port, timeout=timeout)
        self._connect_host = connect_host

    def connect(self):
        self.sock = _connect(self._connect_host or self.host, self.port, self.timeout)


def _classify(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "tls", f"сертификат не прошёл проверку: {verify_ru(exc.verify_code, exc.verify_message)}"
    if isinstance(exc, ssl.SSLError):
        return "tls", f"ошибка TLS: {exc.reason or exc}"
    if isinstance(exc, ConnectTimeout):
        return "connect", "нет ответа при установке соединения (тайм-аут)"
    if isinstance(exc, socket.gaierror):
        return "dns", f"имя не найдено в DNS: {exc.strerror or exc}"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout", "нет ответа (тайм-аут)"
    if isinstance(exc, ConnectionRefusedError):
        return "connect", "соединение отклонено (порт закрыт)"
    if isinstance(exc, http.client.HTTPException):
        return "http", f"некорректный ответ сервера: {exc}"
    if isinstance(exc, (UnicodeError, ValueError)):
        return "url", f"некорректный адрес: {exc}"
    if isinstance(exc, OSError):
        return "connect", f"{exc.strerror or exc}"
    return "http", str(exc)


def fetch(url: str, *, resolve_map: dict[str, str] | None = None, timeout: float = 15.0,
          ca_file: str | None = None, max_redirects: int = 10, max_body: int = 512 * 1024,
          method: str = "GET", allow: Callable[[str], str | None] | None = None,
          read_types: tuple[str, ...] | None = ("html", "text/", "xml", "json"),
          allow_downgrade: bool = False, hop_delay: float = 0.0) -> HttpResult:
    """GET с ручным следованием перенаправлениям. Каждый переход проверяет TLS заново.

    allow(url) -> причина запрета или None; вызывается для каждого перехода по перенаправлению.
    read_types — подстроки Content-Type, для которых читается тело (None — всегда).
    """
    resolve_map = resolve_map or {}
    result = HttpResult()
    started = time.monotonic()
    seen: set[tuple[str, str]] = set()
    cookies: dict[str, dict[str, str]] = {}  # только в памяти и только на время одного запроса
    try:
        current = encode_url(url)
    except ValueError as exc:
        result.hops.append(HttpHop(url=url, error=f"некорректный адрес: {exc}", error_kind="url"))
        result.error = result.hops[0].error
        result.total_ms = 0
        return result

    for _ in range(max_redirects + 1):
        hop = HttpHop(url=current)
        result.hops.append(hop)
        hop_started = time.monotonic()
        conn = None
        try:
            parts = urlsplit(current)
            host = parts.hostname or ""
            port = parts.port or (443 if parts.scheme == "https" else 80)
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            connect_host = resolve_map.get(host)
            if parts.scheme == "https":
                conn = _HTTPSConnection(host, port, connect_host=connect_host,
                                        context=_context(ca_file), timeout=timeout)
            elif parts.scheme == "http":
                conn = _HTTPConnection(host, port, connect_host=connect_host, timeout=timeout)
            else:
                raise ValueError(f"неподдерживаемая схема «{parts.scheme}»")
            headers = {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                "Accept-Language": "ru,kk;q=0.8,en;q=0.5",
                "Connection": "close",
            }
            jar = cookies.get(host)
            sent_cookies = repr(sorted((jar or {}).items()))
            if jar:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in sorted(jar.items()))
            conn.request(method, path, headers=headers)
            resp = conn.getresponse()
            for raw_cookie in resp.headers.get_all("Set-Cookie") or []:
                pair = raw_cookie.split(";", 1)[0]
                if "=" in pair:
                    name, value = pair.split("=", 1)
                    cookies.setdefault(host, {})[name.strip()] = value.strip()
            hop.status = resp.status
            hop.server = resp.getheader("Server")
            location = resp.getheader("Location")
            content_type = resp.getheader("Content-Type")
            redirect = 300 <= resp.status < 400 and bool(location)
            readable = read_types is None or any(t in (content_type or "").lower() for t in read_types)
            body = b""
            if method == "GET" and not redirect and readable:
                body = resp.read(max_body)
            nxt = encode_url(urljoin(current, _fix_latin1(location).strip(ASCII_SPACE))) if redirect else None
        except Exception as exc:  # noqa: BLE001 — любая сетевая ошибка превращается в понятный текст
            hop.error_kind, hop.error = _classify(exc)
            hop.elapsed_ms = int((time.monotonic() - hop_started) * 1000)
            result.error = hop.error
            break
        finally:
            if conn is not None:
                conn.close()
        hop.elapsed_ms = int((time.monotonic() - hop_started) * 1000)

        if nxt:
            hop.location = nxt
            # Петля — это повтор адреса при том же наборе cookie (проверка cookie у защиты от ботов — не петля)
            seen.add((current, sent_cookies))
            if (nxt, repr(sorted(cookies.get(urlsplit(nxt).hostname or "", {}).items()))) in seen:
                result.error = "перенаправление по кругу"
                result.too_many_redirects = True
                break
            if urlsplit(current).scheme == "https" and urlsplit(nxt).scheme == "http" and not allow_downgrade:
                result.downgraded_to = nxt
                result.error = f"перенаправляет с HTTPS на незашифрованный HTTP ({nxt}); переход не выполнен"
                break
            reason = allow(nxt) if allow else None
            if reason:
                result.blocked_url, result.blocked_reason = nxt, reason
                break
            current = nxt
            if hop_delay:
                time.sleep(hop_delay)  # пауза и между переходами по перенаправлениям (Crawl-delay)
            continue
        result.final_url = current
        result.final_status = resp.status
        result.body = body
        result.body_read = bool(body) or (method == "GET" and readable)
        result.content_type = content_type
        break
    else:
        result.too_many_redirects = True
        result.error = f"больше {max_redirects} перенаправлений"
    result.total_ms = int((time.monotonic() - started) * 1000)
    return result
