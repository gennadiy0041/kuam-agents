"""Проверка целей и превращение результатов в понятные проблемы с подсказками."""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict
from urllib.parse import urlsplit

from .config import fmt_local
from .net import (VERIFY_EXPIRED, VERIFY_HOSTNAME_MISMATCH, VERIFY_NO_LOCAL_ISSUER,
                  VERIFY_NOT_YET_VALID, VERIFY_SELF_SIGNED, VERIFY_SELF_SIGNED_IN_CHAIN,
                  VERIFY_UNABLE_VERIFY_LEAF, HttpResult, TlsResult, endpoint, endpoint_label, fetch,
                  probe_tls, verify_ru)

SEVERITY_ORDER = {"critical": 4, "high": 3, "warning": 2, "notice": 1, "ok": 0}
SEVERITY_RU = {"critical": "КРИТИЧНО", "high": "ВАЖНО", "warning": "ВНИМАНИЕ", "notice": "К СВЕДЕНИЮ", "ok": "В ПОРЯДКЕ"}
OUTAGE_SEVERITY = {"high": "critical", "normal": "high", "low": "warning"}
# Коды, при которых цель недоступна или её нельзя проверить: остальные её проблемы не считаются решёнными
OUTAGE_CODES = {"DNS_FAIL", "CONNECT_FAIL", "TLS_HANDSHAKE_FAIL", "TLS_EXPIRED", "TLS_SELF_SIGNED",
                "TLS_HOSTNAME_MISMATCH", "TLS_NOT_YET_VALID", "TLS_UNTRUSTED", "TLS_INVALID", "REDIRECT_BROKEN",
                "HTTP_ERROR", "HTTP_5XX", "REDIRECT_LOOP", "CHECK_CRASH"}
# Уровень проверки, на котором обнаруживается проблема. Проверка идёт сверху вниз и останавливается
# на первом сбое: проблемы более глубоких уровней в этот раз проверить нельзя.
LAYERS = {"CHECK_CRASH": -1, "DNS_FAIL": 0, "CONNECT_FAIL": 1,
          "TLS_HANDSHAKE_FAIL": 1.5, "TLS_EXPIRED": 2, "TLS_SELF_SIGNED": 2, "TLS_HOSTNAME_MISMATCH": 2,
          "TLS_NOT_YET_VALID": 2, "TLS_UNTRUSTED": 2, "TLS_INVALID": 2,
          # срок считается только после успешной проверки сертификата — поэтому глубже ошибок проверки
          "TLS_EXPIRING": 2.5,
          "HTTP_ERROR": 3, "HTTP_5XX": 3, "REDIRECT_BROKEN": 3, "REDIRECT_LOOP": 3, "HTTPS_DOWNGRADE": 3,
          "HTTP_STATUS": 4, "SLOW": 4, "NO_HTTPS": 4}
# Коды, после которых проверка дальше не идёт (для расчёта, что в этот раз проверить нельзя)
STOP_CODES = OUTAGE_CODES | {"HTTPS_DOWNGRADE"}
# Проблема слева делает проблемы справа неактуальными (без сообщения «восстановлено»)
SUPERSEDES = {"TLS_EXPIRED": {"TLS_EXPIRING"}}


def worst(severities) -> str:
    best = "ok"
    for sev in severities:
        if SEVERITY_ORDER[sev] > SEVERITY_ORDER[best]:
            best = sev
    return best


def _issuer_label(cert: dict | None) -> str:
    if not cert:
        return "неизвестный издатель"
    issuer = cert["issuer"]
    org, cn = issuer.get("O"), issuer.get("CN")
    if org and cn and cn not in org:
        return f"{org} ({cn})"
    return org or cn or "неизвестный издатель"


def _is_lets_encrypt(cert: dict | None) -> bool:
    return bool(cert) and "let's encrypt" in (cert["issuer"].get("O", "") or "").lower()


def _is_self_signed(cert: dict | None) -> bool:
    return bool(cert) and cert["issuer"] == cert["subject"]


def _is_plesk_default(cert: dict | None) -> bool:
    if not cert:
        return False
    text = " ".join(cert["issuer"].values()).lower()
    return "plesk" in text or "odin" in text or "parallels" in text


def _renewal_hint(cert: dict | None, host: str, expired: bool) -> str:
    if _is_plesk_default(cert):
        return ("Сервер отдаёт заводской самоподписанный сертификат панели Plesk: для этого домена HTTPS "
                "не настраивали. В Plesk откройте домен → «SSL/TLS-сертификаты» → выпустите бесплатный "
                "сертификат Let's Encrypt и включите автопродление. Если сайт больше не нужен, уберите "
                "ссылки на него с сайта вуза.")
    if _is_self_signed(cert):
        return ("Сертификат самоподписанный, браузеры ему не доверяют. Выпустите сертификат доверенного центра "
                "(например, бесплатный Let's Encrypt) с автопродлением.")
    if _is_lets_encrypt(cert):
        if expired:
            return ("Let's Encrypt выдаёт сертификат на 90 дней, продление должно идти автоматически примерно за "
                    "30 дней до конца. Раз сертификат истёк, автопродление не сработало. Проверьте: запущен ли "
                    "таймер или cron продления (`certbot renew --dry-run`), открыт ли порт 80 для проверки HTTP-01, "
                    "не менялись ли DNS-записи, что в журнале /var/log/letsencrypt/. После продления перезапустите "
                    "веб-сервер.")
        return ("Let's Encrypt обычно продлевает сертификат за 30 дней до конца. Если осталось меньше двух недель, "
                "а он не обновился, автопродление, скорее всего, сломано: проверьте `certbot renew --dry-run` "
                "сейчас, пока сайт работает.")
    issuer = _issuer_label(cert)
    action = "Сертификат истёк" if expired else "Сертификат скоро истечёт"
    return (f"{action}. Издатель — {issuer}: такой сертификат продлевают вручную у поставщика (оплата или перевыпуск, "
            f"затем установка на сервер {host}). Закажите продление заранее: выпуск может занять несколько дней.")


def _issue(target: dict, code: str, severity: str, title: str, details: str, hint: str,
           evidence: dict | None = None, key_suffix: str = "") -> dict:
    return {
        "key": f"{target['name']}|{code}{key_suffix}",
        "target": target["name"],
        "url": target["url"],
        "owner": target.get("owner", "ИТ-отдел"),
        "code": code,
        "severity": severity,
        "title": title,
        "details": details,
        "hint": hint,
        "evidence": evidence or {},
    }


def _tls_issues(target: dict, tls: TlsResult, now: dt.datetime, cfg: dict) -> list[dict]:
    issues: list[dict] = []
    host = tls.host
    outage = OUTAGE_SEVERITY[target["importance"]]
    cert = tls.cert
    ev = {}
    if cert:
        ev = {
            "издатель": _issuer_label(cert),
            "владелец": cert["subject"].get("CN", ""),
            "имена": ", ".join(cert["san"][:6]) or "нет",
            "действует с": fmt_local(cert["not_before"], cfg),
            "действует до": fmt_local(cert["not_after"], cfg),
        }
    if tls.dns_error:
        return [_issue(target, "DNS_FAIL", outage, f"{host}: имя не найдено в DNS",
                       f"DNS не возвращает адрес для {host} ({tls.dns_error}).",
                       "Проверьте DNS-записи домена у регистратора или DNS-хостинга и срок оплаты домена.")]
    if tls.connect_error:
        return [_issue(target, "CONNECT_FAIL", outage, f"{host}: сервер не отвечает",
                       f"Порт {tls.port} на {', '.join(tls.resolved) or host}: {tls.connect_error}.",
                       "Сервер выключен, перегружен или порт закрыт сетевым экраном. Проверьте сервер и сеть.",
                       {"адреса": ", ".join(tls.resolved)})]
    if tls.handshake_error:
        return [_issue(target, "TLS_HANDSHAKE_FAIL", outage, f"{host}: не удаётся установить защищённое соединение",
                       f"Ошибка TLS-рукопожатия: {tls.handshake_error}.",
                       "Проверьте настройки TLS на веб-сервере (протоколы, шифры, сертификат).")]
    if not tls.verified:
        code = tls.verify_code
        expired = code == VERIFY_EXPIRED or (cert and cert["not_after"] <= now)
        if expired and cert and not _is_self_signed(cert):
            ago = (now - cert["not_after"])
            days = ago.days
            when = fmt_local(cert["not_after"], cfg)
            ago_text = f"{days} дн. назад" if days >= 1 else f"{int(ago.total_seconds() // 3600)} ч назад"
            hint = _renewal_hint(cert, host, True)
            details = (f"Сертификат истёк {when} ({ago_text}). Браузеры показывают ошибку безопасности "
                       f"и не открывают сайт.")
            if code == VERIFY_NO_LOCAL_ISSUER:
                details += (" Кроме того, цепочка сертификатов не строится: сервер, по-видимому, передаёт только "
                            "сертификат сайта без промежуточного.")
                hint += (" При установке нового сертификата укажите полную цепочку (fullchain.pem, а не cert.pem), "
                         "иначе часть устройств и программ не откроет сайт и после продления.")
            issues.append(_issue(target, "TLS_EXPIRED", outage, f"{host}: сертификат истёк — сайт закрыт для посетителей",
                                 details, hint, ev))
        elif code in (VERIFY_SELF_SIGNED, VERIFY_SELF_SIGNED_IN_CHAIN) or _is_self_signed(cert):
            extra = ""
            if cert and cert["not_after"] <= now:
                extra = f" К тому же он истёк {fmt_local(cert['not_after'], cfg, with_time=False)}."
            issues.append(_issue(target, "TLS_SELF_SIGNED", outage, f"{host}: недоверенный самоподписанный сертификат",
                                 f"Сервер предъявляет самоподписанный сертификат «{cert['subject'].get('CN', '?') if cert else '?'}», "
                                 f"браузеры показывают ошибку безопасности.{extra}",
                                 _renewal_hint(cert, host, True), ev))
        elif code == VERIFY_HOSTNAME_MISMATCH:
            names = ", ".join(cert["san"]) if cert and cert["san"] else (cert["subject"].get("CN", "?") if cert else "?")
            issues.append(_issue(target, "TLS_HOSTNAME_MISMATCH", outage, f"{host}: сертификат выдан на другое имя",
                                 f"Сертификат выдан для «{names}», а не для {host}. Браузеры показывают ошибку.",
                                 f"Нужен сертификат, в котором есть имя {host} (или подходящий wildcard).", ev))
        elif code == VERIFY_NOT_YET_VALID:
            issues.append(_issue(target, "TLS_NOT_YET_VALID", outage, f"{host}: сертификат ещё не действует",
                                 "Дата начала действия сертификата в будущем.",
                                 "Проверьте часы на сервере и установленный сертификат.", ev))
        elif code in (VERIFY_NO_LOCAL_ISSUER, VERIFY_UNABLE_VERIFY_LEAF):
            issues.append(_issue(target, "TLS_UNTRUSTED", outage, f"{host}: неполная или недоверенная цепочка сертификатов",
                                 f"Проверка не прошла: {verify_ru(code, tls.verify_message)}.",
                                 "Установите на сервер полную цепочку (fullchain), а не только сертификат сайта.", ev))
        else:
            issues.append(_issue(target, "TLS_INVALID", outage, f"{host}: сертификат не прошёл проверку",
                                 f"Ошибка проверки: {verify_ru(code, tls.verify_message)} (код {code}).",
                                 "Проверьте установленный сертификат и цепочку.", ev))
        return issues

    # Проверка прошла: следим за сроком
    if cert:
        days_left = (cert["not_after"] - now).total_seconds() / 86400
        buckets = sorted(cfg["expiry_buckets_days"])
        bucket = next((b for b in buckets if days_left <= b), None)
        if bucket is not None:
            if bucket <= 1:
                sev = "critical"
            elif bucket <= 7:
                sev = "high"
            elif bucket <= 14:
                sev = "warning"
            else:
                sev = "notice"
            whole = max(0, int(days_left))
            issues.append(_issue(target, "TLS_EXPIRING", sev,
                                 f"{host}: сертификат истекает через {whole} дн.",
                                 f"Сертификат действует до {fmt_local(cert['not_after'], cfg)}. После этого сайт "
                                 f"перестанет открываться.", _renewal_hint(cert, host, False), ev,
                                 key_suffix=f"|{bucket}"))
    return issues


def _http_issues(target: dict, http: HttpResult, cfg: dict) -> list[dict]:
    """Проблемы HTTP-уровня. Вызывается только когда соединение с первым адресом установлено
    (для HTTPS — после успешной проверки TLS), поэтому любая ошибка здесь — новая информация."""
    issues: list[dict] = []
    outage = OUTAGE_SEVERITY[target["importance"]]
    hops = http.hops
    first_label = endpoint_label(hops[0].url) if hops else urlsplit(target["url"]).hostname

    if http.downgraded_to:
        # Что ждёт посетителя по HTTP-адресу: один запрос, только заголовки, тело не читается
        probe = fetch(http.downgraded_to, resolve_map=cfg.get("resolve") or {}, timeout=cfg["read_timeout_sec"],
                      ca_file=cfg.get("ca_file"), max_redirects=0, read_types=())
        hop = probe.hops[0] if probe.hops else None
        target_url = http.downgraded_to
        if hop and hop.location and hop.location in {h.url for h in hops}:
            chain = " → ".join([h.url for h in hops] + [target_url, hop.location])
            issues.append(_issue(target, "REDIRECT_LOOP", outage, f"{first_label}: перенаправления по кругу HTTPS ↔ HTTP",
                                 f"{hops[-1].url} отправляет на {target_url}, а оттуда обратно на HTTPS. Браузер покажет "
                                 "ошибку «слишком много перенаправлений» — сайт не открывается.",
                                 "Обычно адрес сайта в настройках CMS указан как http://, а веб-сервер принудительно "
                                 "включает HTTPS. Укажите в CMS адрес https://.", {"цепочка": chain}))
        elif hop and hop.status is None:
            issues.append(_issue(target, "REDIRECT_BROKEN", outage,
                                 f"{first_label}: перенаправляет на неработающий {endpoint_label(target_url, with_scheme=True)}",
                                 f"{hops[-1].url} отправляет посетителей на {target_url} (без шифрования), а там: {probe.error}.",
                                 "Исправьте перенаправление на рабочий HTTPS-адрес."))
        elif hop and hop.status >= 500:
            issues.append(_issue(target, "REDIRECT_BROKEN", outage,
                                 f"{first_label}: перенаправляет на {target_url}, а там ошибка {hop.status}",
                                 f"{hops[-1].url} отправляет посетителей на незашифрованный {target_url}, который "
                                 f"отвечает ошибкой {hop.status}.", "Исправьте перенаправление на рабочий HTTPS-адрес."))
        else:
            status = hop.status if hop else None
            severity = "high" if status and status >= 400 else "warning"
            issues.append(_issue(target, "HTTPS_DOWNGRADE", severity,
                                 f"{first_label}: перенаправляет с HTTPS на незашифрованный HTTP",
                                 f"{hops[-1].url} отправляет посетителей на {target_url} (ответ {status}). Страница "
                                 "открывается без шифрования, браузер помечает её как «Не защищено». Содержимое "
                                 "страницы сторож по HTTP не читал.",
                                 "Настройте перенаправление на HTTPS-адрес (или установите сертификат на целевой адрес)."))
        return issues

    if http.too_many_redirects:
        chain = " → ".join(f"{h.url} ({h.status})" for h in hops)
        issues.append(_issue(target, "REDIRECT_LOOP", outage, f"{first_label}: перенаправления по кругу",
                             f"{first_label} отправляет посетителей по цепочке перенаправлений, которая не заканчивается "
                             f"страницей ({http.error}). Браузер покажет ошибку «слишком много перенаправлений».",
                             "Проверьте правила перенаправления на веб-сервере (часто — домен ↔ www или http ↔ https "
                             "настроены навстречу друг другу).", {"цепочка": chain}))
        return issues

    if http.error:
        bad = hops[-1] if hops else None
        if bad and len(hops) > 1 and endpoint(bad.url) != endpoint(hops[0].url):
            if endpoint(bad.url)[0] != endpoint(hops[0].url)[0]:
                first_label = endpoint_label(hops[0].url, with_scheme=True)
                bad_label = endpoint_label(bad.url, with_scheme=True)
            else:
                bad_label = endpoint_label(bad.url)
            chain = " → ".join(f"{h.url} ({h.status or 'ошибка'})" for h in hops)
            same_host = endpoint(bad.url)[1] == endpoint(hops[0].url)[1]
            where = f"другой адрес того же сервера ({bad.url})" if same_host else bad_label
            issues.append(_issue(target, "REDIRECT_BROKEN", outage,
                                 f"{first_label}: перенаправляет на неработающий {bad_label}",
                                 f"{first_label} отвечает, но отправляет посетителей на {where}, а там: {bad.error}.",
                                 f"Сам {first_label} отвечает: чинить нужно {bad_label} (или исправить перенаправление). "
                                 f"Пока это не сделано, все, кто открывает {first_label}, видят ошибку.",
                                 {"цепочка": chain}))
            return issues
        kind = bad.error_kind if bad else "http"
        title = "страница не отвечает" if kind == "timeout" else "страница не загружается"
        issues.append(_issue(target, "HTTP_ERROR", outage, f"{first_label}: {title}",
                             f"Соединение установлено, но запрос {bad.url if bad else target['url']} не выполнен: "
                             f"{http.error}.",
                             "Сервер принимает соединения, но приложение не отвечает (зависло, перегружено или упало). "
                             "Проверьте приложение, базу данных и журналы веб-сервера."))
        return issues

    status = http.final_status
    if status is None:
        return issues
    expect = target.get("expect_status")  # по умолчанию годится любой 2xx
    host = urlsplit(target["url"]).hostname
    ok = (status in expect) if expect else (200 <= status < 300)
    if status >= 500:
        issues.append(_issue(target, "HTTP_5XX", outage, f"{host}: сервер отвечает ошибкой {status}",
                             f"Итоговая страница {http.final_url} вернула {status}.",
                             "Сбой приложения или базы данных. Смотрите журналы веб-сервера и приложения."))
    elif not ok:
        wanted = ", ".join(map(str, expect)) if expect else "2xx"
        issues.append(_issue(target, "HTTP_STATUS", "high" if status >= 400 else "warning",
                             f"{host}: неожиданный ответ {status}",
                             f"Ожидался код {wanted}, получен {status} ({http.final_url}).",
                             "Возможно, изменился адрес страницы или сломалась настройка сервера."))
    slow = cfg["slow_threshold_sec"] * 1000
    if http.total_ms and http.total_ms > slow and status < 500:
        issues.append(_issue(target, "SLOW", "warning", f"{host}: отвечает медленно",
                             f"Ответ занял {http.total_ms / 1000:.1f} с (порог {cfg['slow_threshold_sec']} с).",
                             "Проверьте нагрузку на сервер и скорость приложения."))
    return issues


def _serialize(tls: TlsResult | None, http: HttpResult | None) -> tuple[dict | None, dict | None]:
    tls_dict = None
    if tls:
        tls_dict = asdict(tls)
        if tls.cert:
            tls_dict["cert"] = {**tls.cert, "not_before": tls.cert["not_before"].isoformat(),
                                "not_after": tls.cert["not_after"].isoformat()}
    http_dict = None
    if http:
        http_dict = asdict(http)
        http_dict.pop("body", None)
    return tls_dict, http_dict


def check_target(target: dict, cfg: dict, now: dt.datetime, probe=None, get=None) -> dict:
    """probe и get подменяют сеть: так агент показывается на вымышленных сайтах без запросов в интернет."""
    probe, get = probe or probe_tls, get or fetch
    url = target["url"]
    parts = urlsplit(url)
    host = parts.hostname or ""
    resolve_map = cfg.get("resolve") or {}
    timeout = cfg["connect_timeout_sec"]
    ca_file = cfg.get("ca_file")
    tls: TlsResult | None = None
    http: HttpResult | None = None
    issues: list[dict] = []
    fetch_args = dict(resolve_map=resolve_map, timeout=cfg["read_timeout_sec"], ca_file=ca_file,
                      max_body=64 * 1024)

    if parts.scheme == "https":
        tls = probe(host, parts.port or 443, connect_host=resolve_map.get(host), timeout=timeout, ca_file=ca_file)
        issues += _tls_issues(target, tls, now, cfg)
        if tls.verified:
            http = get(url, **fetch_args)
            issues += _http_issues(target, http, cfg)
    else:
        http = get(url, **fetch_args)
        first = http.hops[0] if http.hops else None
        unreachable = bool(first and first.error_kind in ("dns", "connect") and len(http.hops) == 1)
        if unreachable:
            outage = OUTAGE_SEVERITY[target["importance"]]
            issues.append(_issue(target, "CONNECT_FAIL", outage, f"{endpoint_label(url)}: сервис не отвечает",
                                 f"{url}: {http.error}. Сервис работает без шифрования (только HTTP), "
                                 "поэтому после восстановления его стоит перевести на HTTPS.",
                                 "Сервер выключен, перегружен или порт закрыт сетевым экраном. Если сервис "
                                 "перенесён или закрыт, уберите ссылки на него с сайта вуза."))
        else:
            issues += _http_issues(target, http, cfg)
        final_scheme = urlsplit(http.final_url).scheme if http.final_url else None
        if final_scheme == "http" and not http.error:
            ip_note = ", по IP-адресу" if host.replace(".", "").isdigit() else ""
            issues.append(_issue(target, "NO_HTTPS", "warning",
                                 f"{endpoint_label(url)}: сервис работает без шифрования (HTTP)",
                                 f"{url} открывается только по HTTP{ip_note}. Данные, включая логины и пароли, "
                                 "передаются открытым текстом, браузер помечает страницу как «Не защищено».",
                                 "Опубликуйте сервис на домене вуза (например, library.<домен вуза>) с сертификатом и "
                                 "перенаправлением с HTTP на HTTPS."))

    tls_dict, http_dict = _serialize(tls, http)
    return {
        "name": target["name"],
        "url": url,
        "owner": target.get("owner"),
        "importance": target["importance"],
        "checked_at": now.isoformat(),
        "status": worst(i["severity"] for i in issues),
        "issues": issues,
        "tls": tls_dict,
        "http": http_dict,
    }


def run_checks(cfg: dict, now: dt.datetime | None = None, probe=None, get=None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    results = []
    for target in cfg["targets"]:
        try:
            results.append(check_target(target, cfg, now, probe, get))
        except Exception as exc:  # noqa: BLE001 — сбой одной цели не должен лишать проверки остальные
            issue = _issue(target, "CHECK_CRASH", "warning", f"{target['url']}: проверка завершилась ошибкой программы",
                           f"{type(exc).__name__}: {exc}",
                           "Это ошибка самого сторожа, а не сайта. Передайте текст разработчику агента.")
            results.append({"name": target["name"], "url": target["url"], "owner": target.get("owner"),
                            "importance": target.get("importance", "normal"), "checked_at": now.isoformat(),
                            "status": "warning", "issues": [issue], "tls": None, "http": None})
    return {
        "organization": cfg["organization"],
        "checked_at": now.isoformat(),
        "results": results,
        "status": worst(r["status"] for r in results),
    }
