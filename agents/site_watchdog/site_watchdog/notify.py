"""Каналы оповещения: файл (всегда), Telegram и почта (если настроены).

Секреты (токен бота, пароль почты) берутся только из переменных окружения и никогда не
попадают в сообщения об ошибках. Сбой одного канала не мешает остальным.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import smtplib
import ssl
import urllib.error
import urllib.request
from email.message import EmailMessage
from pathlib import Path

TELEGRAM_LIMIT = 4000
RE_TOKEN = re.compile(r"^\d+:[A-Za-z0-9_-]+$")


def _mask(text: str, *secrets: str) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def write_file(alerts_dir: Path, text: str, now: dt.datetime) -> Path:
    path = alerts_dir / f"alert-{now.strftime('%Y%m%d-%H%M%S')}.md"
    path.write_text(text, encoding="utf-8")
    try:
        (alerts_dir / "LATEST.md").write_text(text, encoding="utf-8")
    except OSError:
        pass  # LATEST.md может быть открыт другой программой — основной файл уже записан
    return path


def _chunks(text: str, limit: int) -> list[str]:
    out, buf = [], ""
    for para in text.split("\n\n"):
        candidate = f"{buf}\n\n{para}" if buf else para
        if len(candidate) <= limit:
            buf = candidate
            continue
        if buf:
            out.append(buf)
        while len(para) > limit:
            out.append(para[:limit])
            para = para[limit:]
        buf = para
    if buf:
        out.append(buf)
    return out


def send_telegram(cfg: dict, text: str) -> tuple[bool, str]:
    tg = cfg["notify"]["telegram"]
    token_env = tg.get("bot_token_env", "KUAM_WATCHDOG_TG_TOKEN")
    chat_env = tg.get("chat_id_env", "KUAM_WATCHDOG_TG_CHAT")
    token = os.environ.get(token_env, "").strip()
    chat_id = (os.environ.get(chat_env, "") or str(tg.get("chat_id", ""))).strip()
    if not token or not chat_id:
        return False, f"telegram: не настроен (нет {token_env} или {chat_env} в переменных окружения)"
    if not RE_TOKEN.match(token):
        return False, f"telegram: токен в {token_env} имеет неверный формат (ожидается «число:строка»)"
    base = str(tg.get("api_base", "https://api.telegram.org")).rstrip("/")
    if not base.startswith(("https://", "http://")):
        return False, "telegram: api_base должен начинаться с https://"
    sent = 0
    parts = _chunks(text, TELEGRAM_LIMIT)
    total = len(parts)
    for chunk in parts:
        body = json.dumps({"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}).encode()
        req = urllib.request.Request(f"{base}/bot{token}/sendMessage", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20, context=ssl.create_default_context()) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:200].decode("utf-8", "replace")
            return False, _mask(f"telegram: ошибка {exc.code} ({detail}); доставлено частей: {sent} из {total}", token)
        except Exception as exc:  # noqa: BLE001 — сеть, прокси, не-JSON ответ: без URL и токена в тексте
            return False, _mask(f"telegram: не отправлено ({type(exc).__name__}); доставлено частей: {sent} из {total}", token)
        if not isinstance(payload, dict) or not payload.get("ok"):
            detail = payload.get("description") if isinstance(payload, dict) else "ответ не от Telegram"
            return False, _mask(f"telegram: отказ ({detail}); доставлено частей: {sent} из {total}", token)
        sent += 1
    return True, f"telegram: отправлено сообщений: {sent}"


def send_email(cfg: dict, subject: str, text: str) -> tuple[bool, str]:
    em = cfg["notify"]["email"]
    host, port = em.get("smtp_host"), int(em.get("smtp_port", 587))
    to = em.get("to") or []
    if not host or not to or not em.get("from"):
        return False, "email: не настроен (нет smtp_host, from или to)"
    user = os.environ.get(em.get("user_env", "KUAM_WATCHDOG_SMTP_USER"), "").strip()
    password = os.environ.get(em.get("password_env", "KUAM_WATCHDOG_SMTP_PASSWORD"), "")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, em["from"], ", ".join(to)
    msg.set_content(text)
    try:
        if em.get("ssl"):
            with smtplib.SMTP_SSL(host, port, timeout=30, context=ssl.create_default_context()) as smtp:
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                if em.get("starttls", True):
                    smtp.starttls(context=ssl.create_default_context())
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
    except Exception as exc:  # noqa: BLE001 — любой сбой почты не должен мешать другим каналам
        return False, _mask(f"email: ошибка отправки ({type(exc).__name__}: {exc})", password, user)
    return True, f"email: отправлено на {len(to)} адрес(а)"


def _send(cfg: dict, channel: str, text: str, subject: str) -> tuple[bool, str]:
    try:
        if channel == "telegram":
            return send_telegram(cfg, text)
        return send_email(cfg, subject, text)
    except Exception as exc:  # noqa: BLE001 — страховка: канал не должен ронять запуск
        return False, f"{channel}: сбой ({type(exc).__name__})"


def external_channels(cfg: dict) -> list[str]:
    return [c for c in ("telegram", "email") if cfg["notify"].get(c, {}).get("enabled")]


def dispatch_events(cfg: dict, alerts_dir: Path, events: list[dict], notes: list[str], now: dt.datetime,
                    render) -> tuple[list[str], set[str]]:
    """Рассылает события по каналам: в каждый канал — только то, что ему ещё не сообщено.

    render(events, notes) -> (текст, тема). Возвращает (журнал, каналы, принявшие сообщение).
    Файл пишется всегда (журнал всех событий); как канал доставки он считается, только если
    внешние каналы не настроены.
    """
    log: list[str] = []
    delivered: set[str] = set()
    full_text, _ = render(events, [x["text"] for x in notes])
    try:
        log.append(f"файл: {write_file(alerts_dir, full_text, now).name}")
        delivered.add("file")
    except OSError as exc:
        log.append(f"файл: не записан ({exc})")
    for channel in external_channels(cfg):
        own = [e for e in events if channel in e["channels"]]
        own_notes = [x["text"] for x in notes if channel in x["channels"]]
        if not own and not own_notes:
            continue
        text, subject = render(own, own_notes)
        ok, line = _send(cfg, channel, text, subject)
        log.append(line)
        if ok:
            delivered.add(channel)
    return log, delivered


def dispatch(cfg: dict, alerts_dir: Path, text: str, subject: str, now: dt.datetime) -> tuple[list[str], bool]:
    """Рассылает готовый текст во все каналы (недельный отчёт). Возвращает (журнал, доставлено ли)."""
    log: list[str] = []
    file_ok = False
    try:
        log.append(f"файл: {write_file(alerts_dir, text, now).name}")
        file_ok = True
    except OSError as exc:
        log.append(f"файл: не записан ({exc})")
    external = external_channels(cfg)
    ok_all = True
    for channel in external:
        ok, line = _send(cfg, channel, text, subject)
        ok_all = ok_all and ok
        log.append(line)
    return log, (ok_all if external else file_ok)
