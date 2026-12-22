"""Регрессионные тесты на 22 дефекта, найденных независимой проверкой кода."""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import OPENSSL, TestPKI, free_port, start_json_api, start_server  # noqa: E402

from site_watchdog import checks as checks_mod  # noqa: E402
from site_watchdog.audit import validate  # noqa: E402
from site_watchdog.checks import run_checks  # noqa: E402
from site_watchdog.config import DEFAULTS, _merge, load_config  # noqa: E402
from site_watchdog.crawl import crawl_site  # noqa: E402
from site_watchdog.notify import dispatch  # noqa: E402
from site_watchdog.robots import RobotsRules  # noqa: E402
from site_watchdog.state import RunLock, commit, decide, load_state, save_state  # noqa: E402

HTML = {"Content-Type": "text/html; charset=utf-8"}
OK = (200, HTML, "<html><title>ok</title><body><p>ok</p></body></html>")
T0 = dt.datetime(2026, 11, 10, 6, 0, tzinfo=dt.timezone.utc)
TODAY = dt.date(2026, 11, 10)


def base_cfg(**extra):
    cfg = _merge(DEFAULTS, extra)
    cfg["connect_timeout_sec"] = 3
    cfg["read_timeout_sec"] = 2
    for t in cfg["targets"]:
        t.setdefault("owner", "ИТ")
        t.setdefault("importance", "high")
    return cfg


def by_name(run):
    return {r["name"]: r for r in run["results"]}


def codes(run, name):
    return [i["code"] for i in by_name(run)[name]["issues"]]


@unittest.skipUnless(OPENSSL, "нужен openssl")
class CheckRegressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        cls.pki = TestPKI()
        day = dt.timedelta(days=1)
        good = cls.pki.issue("good", ["good.test"], now - day, now + 80 * day)
        old = cls.pki.issue("old", ["old.test"], now - 90 * day, now - day)
        forever = cls.pki.issue("forever", ["forever.test"], now - day, dt.datetime(9999, 12, 31, 23, 59, 59))
        cls.closed = free_port()

        def hang(handler):
            time.sleep(4)
            return OK

        cls.plain, cls.plain_h = start_server({"/": OK})
        cls.old_srv, _ = start_server({"/": OK, "/bib/": OK}, old)
        cyr = "/ru/новости".encode("utf-8").decode("latin-1")
        routes = {
            "/": OK,
            "/hang": hang,
            "/to-closed": (301, {"Location": f"https://good.test:{cls.closed}/"}, ""),
            "/to-http": (301, {"Location": f"http://127.0.0.1:{cls.plain.server_address[1]}/"}, ""),
            "/bad-port": (301, {"Location": "https://good.test:999999/"}, ""),
            "/bad-ipv6": (302, {"Location": "http://[::1/"}, ""),
            "/cyr": (301, {"Location": cyr}, ""),
            quote("/ru/новости"): OK,
        }
        cls.good_srv, _ = start_server(routes, good)
        cls.forever_srv, _ = start_server({"/": OK}, forever)
        plain_redirect = {"/bib/": (301, {"Location": f"https://old.test:{cls.old_srv.server_address[1]}/bib/"}, "")}
        cls.plain2, _ = start_server(plain_redirect)
        g = cls.good_srv.server_address[1]
        cls.cfg = base_cfg(ca_file=cls.pki.ca, resolve={h: "127.0.0.1" for h in ("good.test", "old.test", "forever.test")},
                           targets=[
                               {"name": "hang", "url": f"https://good.test:{g}/hang"},
                               {"name": "to-closed", "url": f"https://good.test:{g}/to-closed"},
                               {"name": "to-http", "url": f"https://good.test:{g}/to-http"},
                               {"name": "bad-port", "url": f"https://good.test:{g}/bad-port"},
                               {"name": "bad-ipv6", "url": f"https://good.test:{g}/bad-ipv6"},
                               {"name": "cyr", "url": f"https://good.test:{g}/cyr"},
                               {"name": "forever", "url": f"https://forever.test:{cls.forever_srv.server_address[1]}/"},
                               {"name": "http-to-bad-https", "url": f"http://127.0.0.1:{cls.plain2.server_address[1]}/bib/",
                                "importance": "normal"},
                           ])
        cls.check_run = None

    @classmethod
    def tearDownClass(cls):
        for s in (cls.plain, cls.old_srv, cls.good_srv, cls.forever_srv, cls.plain2):
            s.shutdown()
            s.server_close()
        cls.pki.cleanup()

    def result(self):
        if CheckRegressions.check_run is None:
            CheckRegressions.check_run = run_checks(self.cfg, dt.datetime.now(dt.timezone.utc))
        return CheckRegressions.check_run

    def test_01_hanging_app_after_good_tls_is_outage(self):
        r = self.result()
        self.assertEqual(codes(r, "hang"), ["HTTP_ERROR"])
        self.assertEqual(by_name(r)["hang"]["status"], "critical")

    def test_01b_redirect_to_closed_port_same_host(self):
        self.assertEqual(codes(self.result(), "to-closed"), ["REDIRECT_BROKEN"])

    def test_01c_http_target_redirecting_to_broken_https(self):
        self.assertEqual(codes(self.result(), "http-to-bad-https"), ["REDIRECT_BROKEN"])

    def test_03_bad_location_does_not_crash_all_checks(self):
        r = self.result()
        self.assertEqual(len(r["results"]), len(self.cfg["targets"]))
        self.assertEqual(codes(r, "bad-port"), ["HTTP_ERROR"])
        self.assertEqual(codes(r, "bad-ipv6"), ["HTTP_ERROR"])

    def test_04_https_to_http_downgrade_not_followed(self):
        self.assertEqual(codes(self.result(), "to-http"), ["HTTPS_DOWNGRADE"])
        self.assertEqual(self.plain_h.requested, ["/"], "по HTTP — только один запрос-проба (заголовки, тело не читается)")

    def test_07_cyrillic_location_is_followed(self):
        self.assertEqual(codes(self.result(), "cyr"), [])

    def test_08_certificate_until_9999_does_not_crash(self):
        self.assertEqual(codes(self.result(), "forever"), [])

    def test_isolation_one_target_crash(self):
        cfg = base_cfg(targets=[{"name": "a", "url": "https://a.invalid/"}, {"name": "b", "url": "https://b.invalid/"}])
        real = checks_mod.check_target

        def boom(target, cfg_, now, *net):
            if target["name"] == "a":
                raise RuntimeError("сбой")
            return real(target, cfg_, now, *net)
        with mock.patch.object(checks_mod, "check_target", side_effect=boom):
            r = run_checks(cfg, T0)
        self.assertEqual(codes(r, "a"), ["CHECK_CRASH"])
        self.assertEqual(codes(r, "b"), ["DNS_FAIL"])


class ConnectVsReadTimeout(unittest.TestCase):
    def test_connect_timeout_is_unreachable_not_hung_app(self):
        import socket
        cfg = base_cfg(targets=[{"name": "ip", "url": "http://192.0.2.10/bib/", "importance": "normal"}])
        with mock.patch("site_watchdog.net.socket.create_connection", side_effect=socket.timeout("timed out")):
            r = run_checks(cfg, T0)
        self.assertEqual(codes(r, "ip"), ["CONNECT_FAIL"])


def issue(key, severity, title="t"):
    target, code = key.split("|")[:2]
    return {"key": key, "target": target, "severity": severity, "title": title, "details": "d", "hint": "h",
            "owner": "ИТ", "url": "https://x/", "code": code, "evidence": {}}


TEST_TARGETS = ["site", "s", "m", "p", "a", "b"] + [f"s{i}" for i in range(20)]


def run_with(*issues):
    """Запуск, в котором проверены все тестовые цели (как в боевом запуске: у каждого результата есть имя)."""
    names = list(dict.fromkeys(TEST_TARGETS + [i["target"] for i in issues]))
    return {"results": [{"name": n, "issues": [i for i in issues if i["target"] == n]} for n in names]}


class StateRegressions(unittest.TestCase):
    cfg = base_cfg()

    def step(self, state, run, at, delivered=True):
        events, new = decide(state, run, self.cfg, at)
        return [e["type"] for e in events], commit(new, events, at, delivered)

    def test_02_16_undelivered_alert_is_repeated(self):
        crit = issue("site|CONNECT_FAIL", "critical")
        types, state = self.step({}, run_with(crit), T0, delivered=False)
        self.assertEqual(types, ["new"])
        types, state = self.step(state, run_with(crit), T0 + dt.timedelta(hours=1))
        self.assertEqual(types, ["new"], "не доставлено — сообщить снова")
        types, _ = self.step(state, run_with(crit), T0 + dt.timedelta(hours=2))
        self.assertEqual(types, [])

    def test_02_undelivered_recovery_is_repeated(self):
        crit = issue("site|HTTP_5XX", "critical")
        _, state = self.step({}, run_with(crit), T0)
        types, state = self.step(state, run_with(), T0 + dt.timedelta(hours=1), delivered=False)
        self.assertEqual(types, ["resolved"])
        types, state = self.step(state, run_with(), T0 + dt.timedelta(hours=2))
        self.assertEqual(types, ["resolved"])
        self.assertEqual(state["open"], {})

    def test_06_expiring_to_expired_is_not_recovery(self):
        _, state = self.step({}, run_with(issue("s|TLS_EXPIRING|1", "critical")), T0)
        types, _ = self.step(state, run_with(issue("s|TLS_EXPIRED", "critical")), T0 + dt.timedelta(hours=1))
        self.assertEqual(types, ["new"])

    def test_20_outage_does_not_fake_recovery_and_keeps_first_seen(self):
        _, state = self.step({}, run_with(issue("s|TLS_EXPIRED", "critical")), T0)
        types, state = self.step(state, run_with(issue("s|CONNECT_FAIL", "critical")), T0 + dt.timedelta(hours=1))
        self.assertEqual(types, [], "смена вида сбоя — продолжение той же аварии: ни «новой», ни «восстановлено»")
        types, state = self.step(state, run_with(issue("s|TLS_EXPIRED", "critical")), T0 + dt.timedelta(hours=2))
        self.assertEqual(types, [])
        self.assertEqual(state["open"]["s|TLS_EXPIRED"]["first_seen"], T0.isoformat())
        types, state = self.step(state, run_with(), T0 + dt.timedelta(hours=3))
        self.assertEqual(types, ["resolved"], "авария закончилась — одно «восстановлено»")

    def test_18_corrupted_state_recovered(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "state.json"
        path.write_text("", encoding="utf-8")
        state, note = load_state(path)
        self.assertEqual(state["open"], {})
        self.assertIn("повреждён", note)
        self.assertTrue(any(p.name.startswith("state.json.corrupt-") for p in tmp.iterdir()))

    def test_18_config_with_bom(self):
        tmp = Path(tempfile.mkdtemp()) / "config.json"
        tmp.write_bytes("﻿{\"targets\": []}".encode("utf-8"))
        self.assertEqual(load_config(tmp)["targets"], [])

    def test_21_save_state_retries_when_file_locked(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "state.json"
        real_replace = os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("locked")
            return real_replace(src, dst)
        with mock.patch("site_watchdog.state.os.replace", side_effect=flaky), mock.patch("site_watchdog.state.time.sleep"):
            save_state(path, {"open": {}, "runs": 1})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["runs"], 1)
        self.assertEqual([p.name for p in tmp.iterdir()], ["state.json"], "временных файлов не осталось")

    def test_21_parallel_run_lock(self):
        lock = Path(tempfile.mkdtemp()) / "run.lock"
        with RunLock(lock, wait_sec=0):
            with self.assertRaises(RuntimeError):
                with RunLock(lock, wait_sec=0):
                    pass
        self.assertFalse(lock.exists())


class NotifyRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tg_cfg(self, base):
        return _merge(DEFAULTS, {"notify": {"telegram": {"enabled": True, "api_base": base,
                                                          "bot_token_env": "T_TOKEN", "chat_id_env": "T_CHAT"}}})

    def test_17_token_whitespace_stripped_and_never_leaked(self):
        server, handler = start_json_api({"ok": True})
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            with mock.patch.dict(os.environ, {"T_TOKEN": "123:SECRET-abc \r\n", "T_CHAT": " 42 "}):
                log, ok = dispatch(self.tg_cfg(base), self.tmp, "текст", "тема", T0)
            self.assertTrue(ok)
            self.assertEqual(handler.captured[0]["path"], "/bot123:SECRET-abc/sendMessage")
            with mock.patch.dict(os.environ, {"T_TOKEN": "123:SECRET-abc", "T_CHAT": "42"}):
                log, ok = dispatch(self.tg_cfg("api.telegram.org"), self.tmp, "текст", "тема", T0)
            self.assertFalse(ok)
            self.assertFalse(any("SECRET" in line for line in log))
            with mock.patch.dict(os.environ, {"T_TOKEN": "bad token SECRET", "T_CHAT": "42"}):
                log, ok = dispatch(self.tg_cfg(base), self.tmp, "текст", "тема", T0)
            self.assertFalse(any("SECRET" in line for line in log))
        finally:
            server.shutdown()

    def test_19_channel_failures_are_isolated(self):
        server, handler = start_json_api({"ok": True})
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            with mock.patch.dict(os.environ, {"T_TOKEN": "1:a", "T_CHAT": "2"}), \
                    mock.patch("site_watchdog.notify.write_file", side_effect=PermissionError("занят")):
                log, ok = dispatch(self.tg_cfg(base), self.tmp, "текст", "тема", T0)
            self.assertTrue(ok, "файл не записался, но Telegram доставил")
            self.assertEqual(len(handler.captured), 1)
        finally:
            server.shutdown()

    def test_19_non_json_reply_from_proxy(self):
        server, _ = start_json_api(lambda h: "<html>proxy</html>")
        try:
            with mock.patch.dict(os.environ, {"T_TOKEN": "1:a", "T_CHAT": "2"}):
                log, ok = dispatch(self.tg_cfg(f"http://127.0.0.1:{server.server_address[1]}"), self.tmp, "т", "т", T0)
            self.assertFalse(ok)
        finally:
            server.shutdown()


NAV = "<nav><a href='/'>Главная</a></nav><header>Сегодня: 10 ноября 2026</header>"


def page(body):
    return (200, HTML, f"<html><head><title>t</title></head><body>{NAV}<main>{body}</main></body></html>")


CRAWL_HTML = page


class CrawlRegressions(unittest.TestCase):
    def cfg(self, **crawl):
        return base_cfg(crawl={"max_pages": 30, "delay_sec": 0, **crawl})

    def test_09_redirects_obey_robots_host_and_documents(self):
        other, other_h = start_server({"*": OK})
        routes = {
            "/robots.txt": (200, {"Content-Type": "text/plain"}, "User-agent: *\nDisallow: /private/\n"),
            "/": page("<a href='/old'>old</a> <a href='/go'>go</a> <a href='/doc'>doc</a>"),
            "/old": (301, {"Location": "/private/x"}, ""),
            "/go": (302, {"Location": f"http://localhost:{other.server_address[1]}/secret"}, ""),
            "/doc": (302, {"Location": "/files/plan.pdf"}, ""),
            "/private/x": page("секрет"),
            "/files/plan.pdf": (200, {"Content-Type": "application/pdf"}, b"%PDF" * 1000),
        }
        srv, h = start_server(routes)
        try:
            facts = crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/", self.cfg(), today=TODAY)
        finally:
            srv.shutdown()
            other.shutdown()
        self.assertNotIn("/private/x", h.requested)
        self.assertNotIn("/files/plan.pdf", h.requested)
        self.assertEqual(other_h.requested, [])
        self.assertGreaterEqual(facts["disallowed_by_robots"], 1)
        self.assertEqual(facts["documents_linked"].get("pdf"), 1)

    def test_10_robots_unavailable_means_no_crawl(self):
        srv, h = start_server({"/robots.txt": (503, HTML, "down"), "/": page("x")})
        try:
            facts = crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/", self.cfg(), today=TODAY)
        finally:
            srv.shutdown()
        self.assertEqual(h.requested, ["/robots.txt"])
        self.assertIn("RFC 9309", facts["start_error"]["error"])

    def test_11_robots_longest_match_and_wildcards(self):
        rules = RobotsRules("User-agent: *\nAllow: /\nDisallow: /admin/\nDisallow: /*?print=\nDisallow: /*.php$\n"
                            "Crawl-delay: 2\n", "KUAM-SiteWatchdog/1.0")
        self.assertFalse(rules.allowed("/admin/x"))
        self.assertFalse(rules.allowed("/news?print=1"))
        self.assertFalse(rules.allowed("/login.php"))
        self.assertTrue(rules.allowed("/login.php?x=1"))
        self.assertTrue(rules.allowed("/news"))
        self.assertEqual(rules.crawl_delay, 2)
        own = RobotsRules("User-agent: kuam-sitewatchdog\nDisallow: /\n\nUser-agent: *\nAllow: /\n", "KUAM-SiteWatchdog/1.0")
        self.assertFalse(own.allowed("/"))

    def test_12_non_html_not_read_and_counted_in_limit(self):
        links = " ".join(f"<a href='/download.php?id={i}'>{i}</a>" for i in range(10))
        routes = {"/": page(links), "*": (200, {"Content-Type": "application/pdf"}, b"%PDF" * 50000)}
        srv, h = start_server(routes)
        try:
            facts = crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/", self.cfg(max_pages=4), today=TODAY)
        finally:
            srv.shutdown()
        self.assertLessEqual(facts["requests_made"], 4)
        self.assertGreaterEqual(facts["documents_linked"].get("application/pdf", 0), 1)
        self.assertTrue(facts["limit_reached"])

    def test_13_header_date_does_not_make_pages_fresh(self):
        routes = {"/": page("<a href='/news'>н</a> <a href='/dorm'>о</a>"),
                  "/news": page("<p>15.01.2025 Последняя новость</p>"),
                  "/dorm": page("<p>Обновлено 01.09.2023</p>")}
        srv, _ = start_server(routes)
        try:
            facts = crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/", self.cfg(), today=TODAY)
        finally:
            srv.shutdown()
        self.assertEqual(facts["latest_date_on_site"], "2025-01-15")

    def test_14_15_cyrillic_links_crawled_and_bad_links_skipped(self):
        routes = {"/": page("<a href='/ru/кафедра-истории'>к</a> <a href='/news/item 5'>н</a> "
                            "<a href='http://[2001:db8::1/путь'>x</a> <a href='http://127.0.0.1:80080/'>y</a>"),
                  quote("/ru/кафедра-истории"): page("<p>Кафедра истории</p>"),
                  "/news/item%205": page("<p>Новость</p>")}
        srv, h = start_server(routes)
        try:
            facts = crawl_site(f"http://127.0.0.1:{srv.server_address[1]}/", self.cfg(), today=TODAY)
        finally:
            srv.shutdown()
        self.assertIn(quote("/ru/кафедра-истории"), h.requested)
        self.assertIn("/news/item%205", h.requested)
        self.assertEqual(facts["broken_links"], [])
        self.assertGreaterEqual(facts["bad_links_skipped"], 2)


class AuditCliRegressions(unittest.TestCase):
    def test_15_validate_survives_null_fields(self):
        cfg = base_cfg(targets=[], checklist=[{"id": "x", "item": "i", "source": "s"}])
        facts = [{"start_url": "http://s/", "pages": [{"url": "http://s/"}], "broken_links": [], "insecure_links": [],
                  "checklist": []}]
        raw = {"summary": "ok", "findings": [
            {"severity": "high", "category": "полнота", "urls": ["http://s/"], "problem": None, "evidence": None,
             "fix": "f", "addressee": "a"},
            {"severity": "high", "category": "полнота", "urls": [None], "problem": "p", "evidence": "e", "fix": "f",
             "addressee": "a"}],
            "checklist": [{"id": "x", "status": "выполнено", "comment": None}]}
        result, problems = validate(raw, facts, cfg)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["checklist"], [])
        self.assertTrue(problems)

    def _project(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "r" / "crawl").mkdir(parents=True)
        facts = [{"site": "s", "start_url": "http://s/", "start_error": None, "pages_ok": 1, "pages_failed": 0,
                  "limit_reached": False, "not_crawled_left_in_queue": 0, "robots": "robots.txt учтён",
                  "latest_date_on_site": None, "latest_date_url": None, "copyright_years_in_footer": [],
                  "insecure_links": [], "thin_pages": [], "pages": [{"url": "http://s/"}], "broken_links": [],
                  "checklist": []}]
        (tmp / "r" / "crawl" / "facts-latest.json").write_text(json.dumps(facts), encoding="utf-8")
        config = {"targets": [], "checklist": [], "paths": {"reports": "r", "state": "s", "alerts": "a"}}
        (tmp / "config.json").write_text(json.dumps(config), encoding="utf-8")
        answer = tmp / "answer.json"
        answer.write_bytes("﻿".encode("utf-8") + json.dumps(
            {"summary": "ok", "findings": [], "checklist": []}).encode("utf-8"))
        return tmp, answer

    def test_15_22_ingest_with_bom_and_no_notify(self):
        from site_watchdog.__main__ import main
        tmp, answer = self._project()
        code = main(["audit", "--config", str(tmp / "config.json"), "--ingest", str(answer), "--no-notify"])
        self.assertEqual(code, 0)
        self.assertTrue((tmp / "r" / "weekly-latest.md").exists())
        alerts = tmp / "a"
        self.assertFalse(alerts.exists() and any(alerts.iterdir()), "с --no-notify оповещения не создаются")

    def test_02_check_no_notify_keeps_state(self):
        from site_watchdog.__main__ import cmd_check
        tmp = Path(tempfile.mkdtemp())
        cfg = base_cfg(targets=[{"name": "dead", "url": f"https://127.0.0.1:{free_port()}/"}],
                       paths={"reports": str(tmp / "r"), "state": str(tmp / "s"), "alerts": str(tmp / "a")})
        cfg["_base_dir"] = str(tmp)
        with mock.patch("site_watchdog.__main__.tcp_reachable", return_value=True):
            cmd_check(cfg, notify=False, now=T0)
            self.assertFalse((tmp / "s" / "state.json").exists())
            cmd_check(cfg, notify=True, now=T0 + dt.timedelta(minutes=10))
        self.assertTrue(any(p.name.startswith("alert-") for p in (tmp / "a").iterdir()),
                        "после --no-notify плановый запуск всё равно сообщает")

    def test_20_no_own_connectivity_changes_nothing(self):
        from site_watchdog.__main__ import cmd_check
        tmp = Path(tempfile.mkdtemp())
        cfg = base_cfg(targets=[{"name": "dead", "url": f"https://127.0.0.1:{free_port()}/"}],
                       paths={"reports": str(tmp / "r"), "state": str(tmp / "s"), "alerts": str(tmp / "a")})
        cfg["_base_dir"] = str(tmp)
        with mock.patch("site_watchdog.__main__.tcp_reachable", return_value=False):
            code = cmd_check(cfg, notify=True, now=T0)
        self.assertEqual(code, 4)
        self.assertFalse((tmp / "s" / "state.json").exists())
        self.assertFalse(any((tmp / "a").iterdir()))


if __name__ == "__main__":
    unittest.main()
