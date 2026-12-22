"""Проверки TLS/HTTP на локальных стендах с настоящими сертификатами разных состояний."""

from __future__ import annotations

import datetime as dt
import ssl
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import OPENSSL, TestPKI, free_port, start_server  # noqa: E402

from site_watchdog.checks import run_checks  # noqa: E402
from site_watchdog.config import DEFAULTS, _merge  # noqa: E402
from site_watchdog.der import parse_certificate  # noqa: E402

HTML = {"Content-Type": "text/html; charset=utf-8"}


@unittest.skipUnless(OPENSSL, "нужен openssl для выпуска тестовых сертификатов")
class LocalStandTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        cls.now = now
        cls.pki = TestPKI()
        day = dt.timedelta(days=1)
        certs = {
            "good": cls.pki.issue("good", ["good.test"], now - day, now + 80 * day),
            "soon": cls.pki.issue("soon", ["soon.test"], now - day, now + 5 * day + dt.timedelta(hours=2)),
            "old": cls.pki.issue("old", ["old.test"], now - 100 * day, now - 2 * day),
            "wrong": cls.pki.issue("wrong", ["other.test"], now - day, now + 80 * day),
            "self": cls.pki.issue("self", ["self.test"], now - day, now + 80 * day, self_signed=True),
        }
        cls.servers = []
        cls.ports = {}
        ok_page = (200, HTML, "<html><title>ok</title><body>ok</body></html>")
        for name, cert in certs.items():
            routes = {"/": ok_page, "/500": (500, HTML, "fail")}
            server, _ = start_server(routes, cert)
            cls.servers.append(server)
            cls.ports[name] = server.server_address[1]
        # good.test/redirect -> old.test (истёк)
        cls.servers[0].RequestHandlerClass.routes["/redirect"] = (
            301, {"Location": f"https://old.test:{cls.ports['old']}/"}, "")
        plain, _ = start_server({"/": ok_page})
        cls.servers.append(plain)
        cls.ports["plain"] = plain.server_address[1]
        cls.closed_port = free_port()
        with open(certs["old"][0], "rb") as fh:
            cls.old_pem = fh.read()

        p = cls.ports
        cfg = _merge(DEFAULTS, {
            "ca_file": cls.pki.ca,
            "resolve": {h: "127.0.0.1" for h in ("good.test", "soon.test", "old.test", "wrong.test", "self.test")},
            "targets": [
                {"name": "good", "url": f"https://good.test:{p['good']}/", "importance": "high"},
                {"name": "soon", "url": f"https://soon.test:{p['soon']}/", "importance": "high"},
                {"name": "old", "url": f"https://old.test:{p['old']}/", "importance": "high"},
                {"name": "wrong", "url": f"https://wrong.test:{p['wrong']}/", "importance": "normal"},
                {"name": "self", "url": f"https://self.test:{p['self']}/", "importance": "low"},
                {"name": "redirect", "url": f"https://good.test:{p['good']}/redirect", "importance": "high"},
                {"name": "err500", "url": f"https://good.test:{p['good']}/500", "importance": "high"},
                {"name": "closed", "url": f"https://good.test:{cls.closed_port}/", "importance": "high"},
                {"name": "nodns", "url": "https://nonexistent.invalid/", "importance": "normal"},
                {"name": "plain", "url": f"http://127.0.0.1:{p['plain']}/", "importance": "normal"},
            ],
        })
        cfg["connect_timeout_sec"] = 5
        cfg["read_timeout_sec"] = 5
        for t in cfg["targets"]:
            t.setdefault("owner", "ИТ-отдел")
        cls.check_run = run_checks(cfg, now)
        cls.by_name = {r["name"]: r for r in cls.check_run["results"]}

    @classmethod
    def tearDownClass(cls):
        for s in cls.servers:
            s.shutdown()
            s.server_close()
        cls.pki.cleanup()

    def codes(self, name):
        return [i["code"] for i in self.by_name[name]["issues"]]

    def test_good_site_has_no_issues(self):
        self.assertEqual(self.codes("good"), [])
        self.assertEqual(self.by_name["good"]["status"], "ok")

    def test_expiring_certificate_warned_in_7_day_bucket(self):
        issues = self.by_name["soon"]["issues"]
        self.assertEqual([i["code"] for i in issues], ["TLS_EXPIRING"])
        self.assertTrue(issues[0]["key"].endswith("|7"))
        self.assertEqual(issues[0]["severity"], "high")
        self.assertIn("через 5 дн.", issues[0]["title"])

    def test_expired_certificate_is_critical_and_page_not_requested(self):
        r = self.by_name["old"]
        self.assertEqual(self.codes("old"), ["TLS_EXPIRED"])
        self.assertEqual(r["status"], "critical")
        self.assertIsNone(r["http"], "при недействительном сертификате данные сайта не запрашиваются")
        self.assertIn("2 дн. назад", r["issues"][0]["details"])

    def test_hostname_mismatch(self):
        self.assertEqual(self.codes("wrong"), ["TLS_HOSTNAME_MISMATCH"])
        self.assertEqual(self.by_name["wrong"]["status"], "high")  # importance normal → high

    def test_self_signed(self):
        self.assertEqual(self.codes("self"), ["TLS_SELF_SIGNED"])
        self.assertEqual(self.by_name["self"]["status"], "warning")  # importance low → warning

    def test_redirect_to_broken_host(self):
        issues = self.by_name["redirect"]["issues"]
        self.assertEqual([i["code"] for i in issues], ["REDIRECT_BROKEN"])
        self.assertIn("old.test", issues[0]["title"])

    def test_server_error(self):
        self.assertEqual(self.codes("err500"), ["HTTP_5XX"])

    def test_closed_port(self):
        self.assertEqual(self.codes("closed"), ["CONNECT_FAIL"])

    def test_dns_failure(self):
        self.assertEqual(self.codes("nodns"), ["DNS_FAIL"])

    def test_plain_http_flagged(self):
        self.assertEqual(self.codes("plain"), ["NO_HTTPS"])

    def test_der_parser_matches_openssl_dates(self):
        der = ssl.PEM_cert_to_DER_cert(self.old_pem.decode("ascii"))
        info = parse_certificate(der)
        self.assertEqual(info["san"], ["old.test"])
        self.assertEqual(info["issuer"]["O"], "Test Watchdog CA")
        self.assertEqual(info["not_after"], self.now - dt.timedelta(days=2))


if __name__ == "__main__":
    unittest.main()
