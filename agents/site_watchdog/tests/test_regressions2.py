"""Регрессионные тесты второго раунда независимой проверки (21 пограничный случай)."""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import OPENSSL, TestPKI, start_json_api, start_server  # noqa: E402
from test_regressions import CRAWL_HTML, base_cfg, codes, issue, run_with  # noqa: E402

from site_watchdog.__main__ import _probes, _render  # noqa: E402
from site_watchdog.audit import validate  # noqa: E402
from site_watchdog.checks import run_checks  # noqa: E402
from site_watchdog.config import DEFAULTS, _merge  # noqa: E402
from site_watchdog.crawl import crawl_site  # noqa: E402
from site_watchdog.net import fetch  # noqa: E402
from site_watchdog.notify import dispatch_events  # noqa: E402
from site_watchdog.robots import RobotsRules  # noqa: E402
from site_watchdog.state import (RunLock, StateUnavailable, commit, decide, fallback_path,  # noqa: E402
                                 load_state, save_state)

HTML = {"Content-Type": "text/html; charset=utf-8"}
OK = (200, HTML, "<html><title>ok</title><body><p>ok</p></body></html>")
T0 = dt.datetime(2026, 11, 10, 6, 0, tzinfo=dt.timezone.utc)
TODAY = dt.date(2026, 11, 10)


def two_channels():
    return _merge(DEFAULTS, {"notify": {"telegram": {"enabled": True}, "email": {"enabled": True, "smtp_host": "x",
                                                                                  "from": "a@x", "to": ["b@x"]}}})


class DeliveryPerChannel(unittest.TestCase):
    def step(self, cfg, state, run, at, delivered):
        events, new = decide(state, run, cfg, at)
        return events, commit(new, events, at, delivered)

    def test_n17_email_failure_repeats_only_for_email(self):
        cfg = two_channels()
        crit = issue("p|CONNECT_FAIL", "critical")
        events, state = self.step(cfg, {}, run_with(crit), T0, {"telegram", "file"})
        self.assertEqual(sorted(events[0]["channels"]), ["email", "telegram"])
        events, state = self.step(cfg, state, run_with(crit), T0 + dt.timedelta(hours=1), {"email", "telegram", "file"})
        self.assertEqual([(e["type"], e["channels"]) for e in events], [("new", ["email"])])
        events, _ = self.step(cfg, state, run_with(crit), T0 + dt.timedelta(hours=2), set())
        self.assertEqual(events, [])

    def test_n4_n18_undelivered_escalation_repeats(self):
        cfg = base_cfg()
        _, state = self.step(cfg, {}, run_with(issue("s|HTTP_STATUS", "warning")), T0, True)
        events, state = self.step(cfg, state, run_with(issue("s|HTTP_STATUS", "high")), T0 + dt.timedelta(hours=1), False)
        self.assertEqual([e["type"] for e in events], ["escalated"])
        events, _ = self.step(cfg, state, run_with(issue("s|HTTP_STATUS", "high")), T0 + dt.timedelta(hours=2), True)
        self.assertEqual([e["type"] for e in events], ["escalated"])

    def test_n2_n15_partial_telegram_delivery_is_not_delivery(self):
        replies = iter([{"ok": True}, {"ok": False, "description": "Too Many Requests"}])
        server, _ = start_json_api(lambda h: next(replies))
        try:
            cfg = _merge(DEFAULTS, {"notify": {"telegram": {"enabled": True, "api_base": f"http://127.0.0.1:{server.server_address[1]}",
                                                             "bot_token_env": "T_TOKEN", "chat_id_env": "T_CHAT"}}})
            events, _ = decide({}, run_with(*[issue(f"s{i}|TLS_EXPIRED", "critical", "x" * 400) for i in range(14)]), cfg, T0)
            with mock.patch.dict(os.environ, {"T_TOKEN": "1:a", "T_CHAT": "2"}):
                log, delivered = dispatch_events(cfg, Path(tempfile.mkdtemp()), events, [], T0, _render(cfg, T0))
            self.assertNotIn("telegram", delivered)
            self.assertTrue(any("1 из 2" in line for line in log))
        finally:
            server.shutdown()

    def test_n3_same_layer_flip_is_continuation(self):
        cfg = base_cfg()
        _, state = self.step(cfg, {}, run_with(issue("s|HTTP_5XX", "critical")), T0, True)
        events, state = self.step(cfg, state, run_with(issue("s|HTTP_ERROR", "critical")), T0 + dt.timedelta(hours=1), True)
        self.assertEqual(events, [], "502 сменилось зависанием — это та же авария")
        events, state = self.step(cfg, state, run_with(issue("s|HTTP_5XX", "critical")), T0 + dt.timedelta(hours=2), True)
        self.assertEqual(events, [])
        self.assertEqual(state["open"]["s|HTTP_5XX"]["first_seen"], T0.isoformat())

    def test_n3_handshake_failure_does_not_resolve_expiring(self):
        cfg = base_cfg()
        _, state = self.step(cfg, {}, run_with(issue("s|TLS_EXPIRING|3", "high")), T0, True)
        events, state = self.step(cfg, state, run_with(issue("s|TLS_HANDSHAKE_FAIL", "critical")), T0 + dt.timedelta(hours=1), True)
        self.assertEqual([e["type"] for e in events], ["new"])
        self.assertIn("s|TLS_EXPIRING|3", state["open"])

    def test_n21_notes_kept_until_delivered_and_readonly_load(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "state.json"
        path.write_text("{битый", encoding="utf-8")
        state, note = load_state(path, readonly=True)
        self.assertTrue(path.exists(), "в пробном режиме файл не переименовывается")
        self.assertIn("повреждён", note)
        state, note = load_state(path)
        self.assertFalse(path.exists())
        self.assertIn("начат заново", note)


class StateFiles(unittest.TestCase):
    def test_n20_locked_state_is_unavailable_not_corrupt(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "state.json"
        path.write_text(json.dumps({"open": {}, "runs": 5}), encoding="utf-8")
        real_open = Path.open

        def locked(self, *a, **k):
            if self.name == "state.json":
                raise PermissionError("занят")
            return real_open(self, *a, **k)
        with mock.patch.object(Path, "open", locked), mock.patch("site_watchdog.state.time.sleep"):
            with self.assertRaises(StateUnavailable):
                load_state(path)
        self.assertTrue(path.exists())

    def test_21_long_lock_falls_back_and_is_read_back(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "state.json"
        path.write_text(json.dumps({"open": {}, "runs": 1, "last_run": "2026-11-10T05:00:00+00:00"}), encoding="utf-8")
        real_replace = os.replace

        def deny_primary(src, dst):
            if Path(dst).name == "state.json":
                raise PermissionError("занят")
            return real_replace(src, dst)
        with mock.patch("site_watchdog.state.os.replace", side_effect=deny_primary), \
                mock.patch("site_watchdog.state.time.sleep"):
            where = save_state(path, {"open": {"k": {}}, "runs": 2, "last_run": "2026-11-10T06:00:00+00:00"})
        self.assertEqual(where, "fallback")
        state, _ = load_state(path)
        self.assertEqual(state["runs"], 2, "берётся более свежее состояние из запасного файла")
        self.assertEqual(save_state(path, state), "primary")
        self.assertFalse(fallback_path(path).exists())

    def test_n14_stale_lock_of_dead_process_is_taken(self):
        lock = Path(tempfile.mkdtemp()) / "state.lock"
        lock.write_text("999999 2026-11-10T06:00:00", encoding="utf-8")
        with RunLock(lock, wait_sec=0):
            self.assertTrue(lock.exists())
        self.assertFalse(lock.exists())

    def test_n19_probes_include_notification_endpoints(self):
        cfg = two_channels()
        probes = _probes(cfg)
        self.assertIn("api.telegram.org:443", probes)
        self.assertIn("x:587", probes)


@unittest.skipUnless(OPENSSL, "нужен openssl")
class NetAndChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        cls.pki = TestPKI()
        cert = cls.pki.issue("site", ["site.test"], now - dt.timedelta(days=1), now + dt.timedelta(days=80))
        cls.plain, cls.plain_h = start_server({"/": OK, "/ru": OK})
        cyr = "/ru/о-кафедрах".encode("utf-8").decode("latin-1")
        from urllib.parse import quote
        routes = {
            "/robots.txt": (200, {"Content-Type": "text/plain"}, ""),
            "/cyr": (301, {"Location": cyr}, ""),
            quote("/ru/о-кафедрах"): OK,
            "/loop": (301, {"Location": "/loop2"}, ""),
            "/loop2": (301, {"Location": "/loop"}, ""),
            "/ru": (301, {"Location": f"http://site.test:{cls.plain.server_address[1]}/ru"}, ""),
        }
        cls.srv, _ = start_server(routes, cert)
        cls.port = cls.srv.server_address[1]
        cls.cfg = base_cfg(ca_file=cls.pki.ca, resolve={"site.test": "127.0.0.1"}, targets=[
            {"name": "cyr", "url": f"https://site.test:{cls.port}/cyr"},
            {"name": "loop", "url": f"https://site.test:{cls.port}/loop"},
        ])

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.plain.shutdown()
        cls.pki.cleanup()

    def test_n1_cyrillic_location_ending_with_kha(self):
        self.assertEqual(codes(run_checks(self.cfg, dt.datetime.now(dt.timezone.utc)), "cyr"), [])

    def test_n6_redirect_loop_named_as_loop(self):
        r = run_checks(self.cfg, dt.datetime.now(dt.timezone.utc))
        self.assertEqual(codes(r, "loop"), ["REDIRECT_LOOP"])
        self.assertNotIn("None", r["results"][1]["issues"][0]["details"])

    def test_n5_n12_https_start_downgrading_to_http_is_start_error(self):
        cfg = base_cfg(crawl={"max_pages": 5, "delay_sec": 0})
        facts = crawl_site(f"https://site.test:{self.port}/ru", cfg, today=TODAY, ca_file=self.pki.ca,
                           resolve_map={"site.test": "127.0.0.1"})
        self.assertIsNotNone(facts["start_error"])
        self.assertEqual(self.plain_h.requested, [])


class CrawlEdges(unittest.TestCase):
    def cfg(self, **crawl):
        return base_cfg(crawl={"max_pages": 30, "delay_sec": 0, **crawl})

    def test_n7_other_port_is_other_site(self):
        other, other_h = start_server({"*": OK})
        p2 = other.server_address[1]
        srv, _ = start_server({"/": CRAWL_HTML(f"<a href='/go'>g</a> <a href='http://127.0.0.1:{p2}/admin/'>a</a>"),
                               "/go": (302, {"Location": f"http://127.0.0.1:{p2}/secret"}, "")})
        try:
            crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/", self.cfg(), today=TODAY)
        finally:
            srv.shutdown()
            other.shutdown()
        self.assertEqual(other_h.requested, [])

    def test_n8_redirect_to_processed_page_not_duplicated(self):
        menu = "<a href='/'>Г</a> <a href='/news'>Н</a> <a href='/about'>О</a> <a href='/contacts'>К</a>"
        routes = {"/": CRAWL_HTML(menu + "<a href='/novosti'>старое</a>"),
                  "/news": CRAWL_HTML(menu + "<p>05.11.2026 Свежая новость</p>"),
                  "/about": CRAWL_HTML(menu + "<p>О нас</p>"), "/contacts": CRAWL_HTML(menu + "<p>Контакты</p>"),
                  "/novosti": (301, {"Location": "/news"}, "")}
        srv, _ = start_server(routes)
        try:
            facts = crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/", self.cfg(), today=TODAY)
        finally:
            srv.shutdown()
        self.assertEqual(facts["pages_ok"], 4)
        self.assertEqual(facts["latest_date_on_site"], "2026-11-05")

    def test_n9_robots_with_bom(self):
        rules = RobotsRules("﻿User-agent: *\r\nDisallow: /private/\r\n", "KUAM-SiteWatchdog/1.0")
        self.assertFalse(rules.allowed("/private/x"))

    def test_n10_crawl_delay_honoured_and_crawl_shortened(self):
        routes = {"/robots.txt": (200, {"Content-Type": "text/plain"}, "User-agent: *\nCrawl-delay: 60\n"),
                  "/": CRAWL_HTML("<a href='/a'>a</a> <a href='/b'>b</a> <a href='/c'>c</a>"), "*": CRAWL_HTML("<p>x</p>")}
        srv, _ = start_server(routes)
        sleeps = []
        try:
            with mock.patch("site_watchdog.crawl.time.sleep", side_effect=sleeps.append):
                facts = crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/", self.cfg(max_minutes=2), today=TODAY)
        finally:
            srv.shutdown()
        self.assertIn(60, sleeps)
        self.assertIn("сокращён", facts["robots"])

    def test_n10_pause_between_redirect_hops(self):
        srv, _ = start_server({"/a": (301, {"Location": "/b"}, ""), "/b": (301, {"Location": "/c"}, ""), "/c": OK})
        sleeps = []
        try:
            with mock.patch("site_watchdog.net.time.sleep", side_effect=sleeps.append):
                res = fetch(f"http://127.0.0.1:{srv.server_address[1]}/a", hop_delay=2)
        finally:
            srv.shutdown()
        self.assertEqual(res.final_status, 200)
        self.assertEqual(sleeps, [2, 2])

    def test_n13_bad_checklist_id_drops_item_not_answer(self):
        cfg = base_cfg(targets=[], checklist=[{"id": "dorm", "item": "i", "source": "s"}])
        facts = [{"start_url": "http://s/", "pages": [{"url": "http://s/"}], "broken_links": [], "insecure_links": [],
                  "checklist": []}]
        raw = {"summary": "ok", "findings": [{"severity": "low", "category": "полнота", "urls": ["http://s/"],
                                              "problem": "p", "evidence": "e", "fix": "f", "addressee": "a"}],
               "checklist": [{"id": ["dorm"], "status": "выполнено", "comment": "x"}, {"id": {"a": 1}}]}
        result, _ = validate(raw, facts, cfg)
        self.assertEqual(len(result["findings"]), 1)
        self.assertEqual(result["checklist"], [])


if __name__ == "__main__":
    unittest.main()
