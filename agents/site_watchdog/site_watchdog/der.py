"""Минимальный разбор X.509-сертификата в DER без внешних библиотек.

Нужен, чтобы прочитать даты, издателя и имена сертификата даже тогда,
когда проверка TLS не проходит (например, сертификат истёк). Сам сертификат
при этом только читается — никакие данные сайта через такое соединение
не запрашиваются.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress

_OID_NAMES = {
    "2.5.4.3": "CN",
    "2.5.4.6": "C",
    "2.5.4.7": "L",
    "2.5.4.8": "ST",
    "2.5.4.10": "O",
    "2.5.4.11": "OU",
}
_OID_SAN = "2.5.29.17"


class DerError(ValueError):
    pass


def _read_tlv(data: bytes, pos: int) -> tuple[int, int, int, int]:
    """Возвращает (tag, начало значения, длина значения, позиция после элемента)."""
    if pos + 2 > len(data):
        raise DerError("обрезанный DER")
    tag = data[pos]
    if tag & 0x1F == 0x1F:
        raise DerError("многобайтовые теги не поддерживаются")
    length = data[pos + 1]
    pos += 2
    if length & 0x80:
        n = length & 0x7F
        if n == 0 or n > 4 or pos + n > len(data):
            raise DerError("некорректная длина")
        length = int.from_bytes(data[pos:pos + n], "big")
        pos += n
    end = pos + length
    if end > len(data):
        raise DerError("элемент выходит за границы")
    return tag, pos, length, end


def _children(data: bytes, start: int, length: int) -> list[tuple[int, int, int]]:
    out = []
    pos, end = start, start + length
    while pos < end:
        tag, vstart, vlen, pos = _read_tlv(data, pos)
        out.append((tag, vstart, vlen))
    return out


def _oid(raw: bytes) -> str:
    if not raw:
        return ""
    first = raw[0]
    parts = [str(first // 40), str(first % 40)]
    value = 0
    for b in raw[1:]:
        value = (value << 7) | (b & 0x7F)
        if not b & 0x80:
            parts.append(str(value))
            value = 0
    return ".".join(parts)


def _string(tag: int, raw: bytes) -> str:
    if tag == 0x1E:  # BMPString
        return raw.decode("utf-16-be", errors="replace")
    if tag == 0x1C:  # UniversalString
        return raw.decode("utf-32-be", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _name(data: bytes, start: int, length: int) -> dict[str, str]:
    result: dict[str, str] = {}
    for _set_tag, set_start, set_len in _children(data, start, length):
        for _seq_tag, seq_start, seq_len in _children(data, set_start, set_len):
            parts = _children(data, seq_start, seq_len)
            if len(parts) < 2:
                continue
            oid = _oid(data[parts[0][1]:parts[0][1] + parts[0][2]])
            vtag, vstart, vlen = parts[1]
            key = _OID_NAMES.get(oid, oid)
            value = _string(vtag, data[vstart:vstart + vlen])
            result[key] = f"{result[key]}, {value}" if key in result else value
    return result


def _time(tag: int, raw: bytes) -> dt.datetime:
    text = raw.decode("ascii")
    if not text.endswith("Z"):
        raise DerError(f"время без зоны UTC: {text}")
    text = text[:-1]
    if tag == 0x17:  # UTCTime YYMMDDHHMM[SS]
        year = int(text[:2])
        year += 2000 if year < 50 else 1900
        rest = text[2:]
    elif tag == 0x18:  # GeneralizedTime YYYYMMDDHHMM[SS]
        year = int(text[:4])
        rest = text[4:]
    else:
        raise DerError(f"неизвестный тип времени {tag:#x}")
    month, day, hour, minute = (int(rest[i:i + 2]) for i in range(0, 8, 2))
    second = int(rest[8:10]) if len(rest) >= 10 else 0
    return dt.datetime(year, month, day, hour, minute, second, tzinfo=dt.timezone.utc)


def _san(data: bytes, start: int, length: int) -> list[str]:
    names = []
    # extnValue — OCTET STRING, внутри SEQUENCE OF GeneralName
    _tag, seq_start, seq_len, _ = _read_tlv(data, start)
    for tag, vstart, vlen in _children(data, seq_start, seq_len):
        raw = data[vstart:vstart + vlen]
        if tag == 0x82:  # dNSName
            names.append(raw.decode("ascii", errors="replace"))
        elif tag == 0x87:  # iPAddress
            try:
                names.append(str(ipaddress.ip_address(raw)))
            except ValueError:
                pass
    return names


def parse_certificate(der: bytes) -> dict:
    """Разбирает сертификат. Возвращает словарь с датами, издателем, владельцем и SAN."""
    _tag, cert_start, cert_len, _ = _read_tlv(der, 0)
    cert_parts = _children(der, cert_start, cert_len)
    if not cert_parts:
        raise DerError("пустой сертификат")
    _tbs_tag, tbs_start, tbs_len = cert_parts[0]
    fields = _children(der, tbs_start, tbs_len)
    idx = 0
    if fields and fields[0][0] == 0xA0:  # [0] version
        idx += 1
    serial = der[fields[idx][1]:fields[idx][1] + fields[idx][2]].hex()
    idx += 2  # serial, signature algorithm
    issuer = _name(der, fields[idx][1], fields[idx][2])
    idx += 1
    validity = _children(der, fields[idx][1], fields[idx][2])
    not_before = _time(validity[0][0], der[validity[0][1]:validity[0][1] + validity[0][2]])
    not_after = _time(validity[1][0], der[validity[1][1]:validity[1][1] + validity[1][2]])
    idx += 1
    subject = _name(der, fields[idx][1], fields[idx][2])
    san: list[str] = []
    for tag, vstart, vlen in fields[idx + 1:]:
        if tag != 0xA3:  # [3] extensions
            continue
        _t, exts_start, exts_len, _ = _read_tlv(der, vstart)
        for _et, ext_start, ext_len in _children(der, exts_start, exts_len):
            parts = _children(der, ext_start, ext_len)
            oid = _oid(der[parts[0][1]:parts[0][1] + parts[0][2]])
            if oid == _OID_SAN:
                octet = parts[-1]
                san = _san(der, octet[1], octet[2])
    return {
        "subject": subject,
        "issuer": issuer,
        "not_before": not_before,
        "not_after": not_after,
        "san": san,
        "serial": serial,
        "sha256": hashlib.sha256(der).hexdigest(),
    }


def hostname_matches(hostname: str, names: list[str]) -> bool:
    """Проверка имени по правилам RFC 6125 (одна звёздочка в крайней левой метке)."""
    host = hostname.lower().rstrip(".")
    for name in names:
        name = name.lower().rstrip(".")
        if name == host:
            return True
        if name.startswith("*."):
            suffix = name[1:]
            if host.endswith(suffix) and host.count(".") == name.count("."):
                return True
    return False
