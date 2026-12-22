"""Логика оповещений (без спама, напоминания, восстановление) и каналы доставки."""

from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import start_json_api, start_smtp  # noqa: E402

from site_watchdog.config import DEFAULTS, _merge  # noqa: E402
from site_watchdog.notify import _chunks, dispatch  # noqa: E402
from site_watchdog.report import alert_text  # noqa: E402
from site_watchdog.state import commit, decide  # noqa: E402


def step(state, run, at, delivered=True):
    events, new = decide(state, run, CFG, at)
    return events, commit(new, events, at, delivered)

CFG = _merge(DEFAULTS, {})
T0 = dt.datetime(2026, 11, 10, 6, 0, tzinfo=dt.timezone.utc)


TEST_TARGETS = ["site", "s", "m", "p", "a", "b"] + [f"s{i}" for i in range(20)]


def run_with(*issues):
    """Запуск, в котором проверены все тестовые цели (как в боевом запуске: у каждого результата есть имя)."""
    names = list(dict.fromkeys(TEST_TARGETS + [i["target"] for i in issues]))
    return {"results": [{"name": n, "issues": [i for i in issues if i["target"] == n]} for n in names]}


def issue(key, severity, title="t"):
    return {"key": key, "target": key.split("|")[0], "severity": severity, "title": title, "details": "d",
            "hint": "h", "owner": "ИТ", "url": "https://x/", "code": key.split("|")[1], "evidence": {}}


class DecideTest(unittest.TestCase):
    def test_new_then_silent_then_reminder_then_resolved(self):
        crit = issue("site|TLS_EXPIRED", "critical")
        events, state = step({}, run_with(crit), T0)
        self.assertEqual([e["type"] for e in events], ["new"])
        events, state = step(state, run_with(crit), T0 + dt.timedelta(hours=1))
        self.assertEqual(events, [], "повторный запуск через час не должен слать то же самое")
        events, state = step(state, run_with(crit), T0 + dt.timedelta(hours=24))
        self.assertEqual([e["type"] for e in events], ["reminder"])
        events, state = step(state, run_with(), T0 + dt.timedelta(hours=25))
        self.assertEqual([e["type"] for e in events], ["resolved"])
        self.assertEqual(state["open"], {})

    def test_notice_is_report_only(self):
        events, state = step({}, run_with(issue("m|TLS_EXPIRING|30", "notice")), T0)
        self.assertEqual(events, [])
        events, _ = step(state, run_with(), T0 + dt.timedelta(days=1))
        self.assertEqual(events, [], "о незаявленной проблеме восстановление не сообщается")

    def test_expiry_bucket_change_is_new_alert_not_recovery(self):
        events, state = step({}, run_with(issue("m|TLS_EXPIRING|14", "warning")), T0)
        self.assertEqual([e["type"] for e in events], ["new"])
        events, state = step(state, run_with(issue("m|TLS_EXPIRING|7", "high")), T0 + dt.timedelta(days=7))
        self.assertEqual([e["type"] for e in events], ["new"])

    def test_escalation(self):
        _, state = step({}, run_with(issue("s|HTTP_STATUS", "warning")), T0)
        events, _ = step(state, run_with(issue("s|HTTP_STATUS", "critical")), T0 + dt.timedelta(hours=1))
        self.assertEqual([e["type"] for e in events], ["escalated"])

    def test_alert_text_is_readable(self):
        events, _ = step({}, run_with(issue("site|TLS_EXPIRED", "critical", "site.example: сертификат истёк")), T0)
        text = alert_text(events, CFG, T0)
        self.assertIn("[КРИТИЧНО] Новая проблема: site.example: сертификат истёк", text)
        self.assertIn("10.11.2026 11:00", text)  # время в UTC+5


class ChannelsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_file_always_written(self):
        log, delivered = dispatch(CFG, self.tmp, "текст", "тема", T0)
        self.assertTrue((self.tmp / "LATEST.md").exists())
        self.assertEqual(len(log), 1)

    def test_telegram_sends_and_splits_long_messages(self):
        server, handler = start_json_api({"ok": True, "result": {}})
        try:
            cfg = _merge(CFG, {"notify": {"telegram": {"enabled": True, "api_base": f"http://127.0.0.1:{server.server_address[1]}",
                                                        "bot_token_env": "T_TOKEN", "chat_id_env": "T_CHAT"}}})
            long_text = "\n\n".join(f"абзац {i} " + "х" * 900 for i in range(10))
            with mock.patch.dict(os.environ, {"T_TOKEN": "123:abc", "T_CHAT": "-100500"}):
                log, delivered = dispatch(cfg, self.tmp, long_text, "тема", T0)
            self.assertIn("telegram: отправлено сообщений: 3", log)
            first = handler.captured[0]
            self.assertEqual(first["path"], "/bot123:abc/sendMessage")
            self.assertEqual(first["json"]["chat_id"], "-100500")
            self.assertTrue(all(len(c["json"]["text"]) <= 4000 for c in handler.captured))
        finally:
            server.shutdown()

    def test_telegram_without_secrets_reports_not_configured(self):
        cfg = _merge(CFG, {"notify": {"telegram": {"enabled": True, "bot_token_env": "NOPE_TOKEN", "chat_id_env": "NOPE_CHAT"}}})
        log, delivered = dispatch(cfg, self.tmp, "x", "тема", T0)
        self.assertTrue(any("не настроен" in line for line in log))

    def test_email_via_smtp(self):
        server = start_smtp()
        try:
            cfg = _merge(CFG, {"notify": {"email": {"enabled": True, "smtp_host": "127.0.0.1",
                                                     "smtp_port": server.server_address[1], "starttls": False,
                                                     "from": "watchdog@kuam.test", "to": ["it@kuam.test"]}}})
            log, delivered = dispatch(cfg, self.tmp, "Сертификат истёк", "[КРИТИЧНО] тест", T0)
            self.assertIn("email: отправлено на 1 адрес(а)", log)
            self.assertEqual(len(server.messages), 1)
            self.assertIn("it@kuam.test", server.messages[0])
        finally:
            server.shutdown()

    def test_chunks_respect_limit(self):
        parts = _chunks("а" * 9000, 4000)
        self.assertEqual([len(p) for p in parts], [4000, 4000, 1000])


if __name__ == "__main__":
    unittest.main()
