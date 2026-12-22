"""Регрессионные тесты третьего раунда независимой проверки (13 случаев)."""

from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import OPENSSL, TestPKI, free_port, start_json_api, start_server  # noqa: E402
from test_regressions import CRAWL_HTML, base_cfg, codes, issue, run_with  # noqa: E402

from site_watchdog.__main__ import _render  # noqa: E402
from site_watchdog.checks import run_checks  # noqa: E402
from site_watchdog.config import DEFAULTS, _merge  # noqa: E402
from site_watchdog.crawl import crawl_site  # noqa: E402
from site_watchdog.net import encode_url  # noqa: E402
from site_watchdog.notify import dispatch_events  # noqa: E402
from site_watchdog.robots import RobotsRules  # noqa: E402
from site_watchdog.state import RunLock, _pid_alive, commit, decide  # noqa: E402

HTML = {"Content-Type": "text/html; charset=utf-8"}
OK = (200, HTML, "<html><title>ok</title><body><p>ok</p></body></html>")
T0 = dt.datetime(2026, 11, 10, 6, 0, tzinfo=dt.timezone.utc)
TODAY = dt.date(2026, 11, 10)


class Incidents(unittest.TestCase):
    cfg = base_cfg()

    def step(self, state, run, at, delivered=True):
        events, new = decide(state, run, self.cfg, at)
        return [e["type"] for e in events], commit(new, events, at, delivered)

    def test_f1_f2_outage_kind_changes_are_one_incident(self):
        hours = iter(range(1, 20))
        _, state = self.step({}, run_with(issue("s|CONNECT_FAIL", "high")), T0)
        for code in ("HTTP_ERROR", "CONNECT_FAIL", "HTTP_5XX", "REDIRECT_BROKEN", "HTTP_ERROR"):
            types, state = self.step(state, run_with(issue(f"s|{code}", "high")), T0 + dt.timedelta(hours=next(hours)))
            self.assertEqual(types, [], f"переход на {code} — та же авария")
        record = next(iter(state["open"].values()))
        self.assertEqual(record["first_seen"], T0.isoformat())
        types, _ = self.step(state, run_with(), T0 + dt.timedelta(hours=10))
        self.assertEqual(types, ["resolved"])

    def test_f3_expiring_not_resolved_by_chain_error(self):
        _, state = self.step({}, run_with(issue("s|TLS_EXPIRING|3", "high")), T0)
        types, state = self.step(state, run_with(issue("s|TLS_UNTRUSTED", "critical")), T0 + dt.timedelta(hours=1))
        self.assertEqual(types, ["new"])
        self.assertIn("s|TLS_EXPIRING|3", state["open"])

    def test_f7_downgrade_stops_check_so_404_is_not_resolved(self):
        _, state = self.step({}, run_with(issue("s|HTTP_STATUS", "high")), T0)
        types, state = self.step(state, run_with(issue("s|HTTPS_DOWNGRADE", "warning")), T0 + dt.timedelta(hours=1))
        self.assertEqual(types, ["new"])
        self.assertIn("s|HTTP_STATUS", state["open"])

    def test_f8_removed_target_is_forgotten_silently(self):
        _, state = self.step({}, run_with(issue("vkr|CONNECT_FAIL", "high")), T0)
        events, new = decide(state, {"results": [{"name": "other", "issues": []}]}, self.cfg, T0 + dt.timedelta(hours=1))
        self.assertEqual(events, [])
        self.assertNotIn("vkr|CONNECT_FAIL", new["open"])


class LockAndNotes(unittest.TestCase):
    def test_f4_undeletable_stale_lock_respects_wait(self):
        lock = Path(tempfile.mkdtemp()) / "state.lock"
        lock.write_text("999999 x", encoding="utf-8")
        started = time.monotonic()
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("занят")):
            with self.assertRaises(RuntimeError):
                with RunLock(lock, wait_sec=2):
                    pass
        self.assertLess(time.monotonic() - started, 6)

    @unittest.skipUnless(sys.platform == "win32", "проверка процессов Windows")
    def test_f6_process_of_other_account_is_alive(self):
        self.assertTrue(_pid_alive(4), "процесс System недоступен для открытия, но жив")
        self.assertTrue(_pid_alive(os.getpid()))
        self.assertFalse(_pid_alive(999999))

    def test_f5_service_note_only_to_channels_that_missed_it(self):
        server, handler = start_json_api({"ok": True})
        try:
            cfg = _merge(DEFAULTS, {"notify": {
                "telegram": {"enabled": True, "api_base": f"http://127.0.0.1:{server.server_address[1]}",
                             "bot_token_env": "T_TOKEN", "chat_id_env": "T_CHAT"},
                "email": {"enabled": True, "smtp_host": "127.0.0.1", "smtp_port": free_port(), "starttls": False,
                          "from": "a@x.test", "to": ["b@x.test"]}}})
            events, state = decide({"pending_notes": [{"text": "Файл состояния повреждён", "channels": ["telegram", "email"]}]},
                                   run_with(), cfg, T0)
            with mock.patch.dict(os.environ, {"T_TOKEN": "1:a", "T_CHAT": "2"}):
                _, delivered = dispatch_events(cfg, Path(tempfile.mkdtemp()), events, state["pending_notes"], T0,
                                               _render(cfg, T0))
            state = commit(state, events, T0, delivered)
            self.assertEqual(state["pending_notes"], [{"text": "Файл состояния повреждён", "channels": ["email"]}])
            sent_before = len(handler.captured)
            events, state = decide(state, run_with(), cfg, T0 + dt.timedelta(hours=1))
            with mock.patch.dict(os.environ, {"T_TOKEN": "1:a", "T_CHAT": "2"}):
                dispatch_events(cfg, Path(tempfile.mkdtemp()), events, state["pending_notes"], T0, _render(cfg, T0))
            self.assertEqual(len(handler.captured), sent_before, "в Telegram заметка повторно не уходит")
        finally:
            server.shutdown()


@unittest.skipUnless(OPENSSL, "нужен openssl")
class DowngradeAndCookies(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        cls.pki = TestPKI()
        cert = cls.pki.issue("site", ["site.test"], now - dt.timedelta(days=1), now + dt.timedelta(days=80))
        cls.https_port = free_port()
        loop_back = {"/": (301, {"Location": f"https://site.test:{cls.https_port}/"}, "")}
        cls.plain, _ = start_server(loop_back)
        cls.closed = free_port()

        def cookie_check(handler):
            if "wd_check=1" in (handler.headers.get("Cookie") or ""):
                return OK
            return (302, {"Location": "/guard", "Set-Cookie": "wd_check=1; Path=/"}, "")

        routes = {
            "/": (301, {"Location": f"http://site.test:{cls.plain.server_address[1]}/"}, ""),
            "/dead": (301, {"Location": f"http://site.test:{cls.closed}/"}, ""),
            "/guard": cookie_check,
        }
        import ssl
        from http.server import ThreadingHTTPServer
        from helpers import Routes
        import threading
        handler = type("H", (Routes,), {"routes": routes, "requested": []})
        cls.srv = ThreadingHTTPServer(("127.0.0.1", cls.https_port), handler)
        cls.srv.handle_error = lambda *a: None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*cert)
        cls.srv.socket = ctx.wrap_socket(cls.srv.socket, server_side=True)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        p = cls.https_port
        cls.cfg = base_cfg(ca_file=cls.pki.ca, resolve={"site.test": "127.0.0.1"}, targets=[
            {"name": "loop", "url": f"https://site.test:{p}/"},
            {"name": "dead", "url": f"https://site.test:{p}/dead"},
            {"name": "guard", "url": f"https://site.test:{p}/guard"},
        ])
        cls.result = run_checks(cls.cfg, dt.datetime.now(dt.timezone.utc))

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.plain.shutdown()
        cls.pki.cleanup()

    def test_f9_https_http_loop_is_critical_loop(self):
        self.assertEqual(codes(self.result, "loop"), ["REDIRECT_LOOP"])

    def test_f9_downgrade_to_closed_port_is_broken_redirect(self):
        self.assertEqual(codes(self.result, "dead"), ["REDIRECT_BROKEN"])

    def test_f12_cookie_check_is_not_a_loop(self):
        self.assertEqual(codes(self.result, "guard"), [])


class CrawlCanonAndBudget(unittest.TestCase):
    def cfg(self, **crawl):
        return base_cfg(crawl={"max_pages": 30, "delay_sec": 0, **crawl})

    def test_f10_canonical_urls(self):
        self.assertEqual(encode_url("http://h.test:80"), "http://h.test/")
        self.assertEqual(encode_url("https://h.test:443/a"), "https://h.test/a")
        self.assertEqual(encode_url("http://h.test/%d0%be"), "http://h.test/%D0%BE")

    def test_f10_redirect_without_slash_not_duplicated(self):
        menu = "<a href='/'>Г</a> <a href='/news'>Н</a> <a href='/about'>О</a>"
        srv, _ = start_server({})
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        srv.RequestHandlerClass.routes.update({
            "/": CRAWL_HTML(menu + "<a href='/index.php'>и</a> <p>05.11.2026 Свежая новость</p>"),
            "/news": CRAWL_HTML(menu + "<p>Новости</p>"), "/about": CRAWL_HTML(menu + "<p>О нас</p>"),
            "/index.php": (301, {"Location": base}, "")})
        try:
            facts = crawl_site(base + "/", self.cfg(), today=TODAY)
        finally:
            srv.shutdown()
        self.assertEqual(facts["pages_ok"], 3)
        self.assertEqual(facts["latest_date_on_site"], "2026-11-05")

    def test_f11_huge_crawl_delay_does_not_crash(self):
        srv, h = start_server({"/robots.txt": (200, {"Content-Type": "text/plain"}, "User-agent: *\nCrawl-delay: 99999999\n"),
                               "/": CRAWL_HTML("<p>x</p>")})
        try:
            facts = crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/", self.cfg(), today=TODAY)
        finally:
            srv.shutdown()
        self.assertIn("больше бюджета", facts["start_error"]["error"])
        self.assertEqual(h.requested, ["/robots.txt"])

    def test_f11_time_budget_stops_crawl(self):
        links = " ".join(f"<a href='/p{i}'>{i}</a>" for i in range(10))
        srv, _ = start_server({"/": CRAWL_HTML(links), "*": CRAWL_HTML("<p>x</p>")})
        clock = {"t": 0.0}

        def fake_sleep(sec):
            clock["t"] += sec
        try:
            with mock.patch("site_watchdog.crawl.time.monotonic", side_effect=lambda: clock["t"]), \
                    mock.patch("site_watchdog.crawl.time.sleep", side_effect=fake_sleep):
                facts = crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/",
                                   self.cfg(delay_sec=30, max_minutes=2), today=TODAY)
        finally:
            srv.shutdown()
        self.assertLessEqual(facts["requests_made"], 4)
        self.assertLessEqual(clock["t"], 120)

    def test_f13_empty_user_agent_group_is_ignored(self):
        rules = RobotsRules("User-agent:\nDisallow:\n\nUser-agent: *\nDisallow: /admin/\n", "KUAM-SiteWatchdog/1.0")
        self.assertFalse(rules.allowed("/admin/"))
        partial = RobotsRules("User-agent: kuam\nDisallow: /\n\nUser-agent: *\nAllow: /\n", "KUAM-SiteWatchdog/1.0")
        self.assertTrue(partial.allowed("/"), "«kuam» — не наш product token")


if __name__ == "__main__":
    unittest.main()
