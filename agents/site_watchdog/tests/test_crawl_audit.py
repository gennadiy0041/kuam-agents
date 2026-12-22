"""Обход тестового сайта и ИИ-аудит через заглушку Claude API."""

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

from helpers import start_json_api, start_server  # noqa: E402

from site_watchdog.audit import AuditError, run_api, validate  # noqa: E402
from site_watchdog.config import DEFAULTS, _merge  # noqa: E402
from site_watchdog.crawl import crawl_site, extract_dates  # noqa: E402

HTML = {"Content-Type": "text/html; charset=utf-8"}
NAV = ("<nav><a href='/'>Главная</a> <a href='/news'>Новости</a> <a href='/kafedra-istorii'>Кафедра истории</a> "
       "<a href='/dorm'>Общежитие</a> <a href='/missing'>Старая страница</a> <a href='/private/x'>Служебное</a> "
       "<a href='/files/plan.pdf'>План</a> <a href='http://10.0.0.5/bib/'>Заказ книг</a></nav>"
       "<footer>© 2000–2024 Тестовый университет. Адрес: ул. Абая, 1. Телефон приёмной 25-42-59.</footer>")


def page(title, body):
    return (200, HTML, f"<html><head><title>{title}</title></head><body>{NAV}<main>{body}</main></body></html>")


ROUTES = {
    "/robots.txt": (200, {"Content-Type": "text/plain"}, "User-agent: *\nDisallow: /private/\n"),
    "/": page("Главная", "<h1>Университет</h1><p>В университете обучается более 10 000 студентов.</p>"
                         "<p>Трудоустройство выпускников — 93%.</p>"),
    "/news": page("Новости", "<h1>Новости</h1><p>15.01.2026 Зимняя сессия завершена. Подробности…</p>"
                             "<p>12 января 2026 года прошла ярмарка вакансий.</p>"),
    "/kafedra-istorii": page("Кафедра истории", "<h1>Кафедра истории</h1>"),
    "/dorm": page("Общежитие", "<h1>Общежитие</h1><p>Студенческое общежитие на 300 мест. В 2024 году "
                               "обучается 3600 студентов, трудоустройство 83,6%.</p>"),
    "/files/plan.pdf": (200, {"Content-Type": "application/pdf"}, b"%PDF"),
}

TODAY = dt.date(2026, 11, 10)


class CrawlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.handler = start_server(ROUTES)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cfg = _merge(DEFAULTS, {"crawl": {"max_pages": 20, "delay_sec": 0}, "checklist": [
            {"id": "dorm", "item": "Свободные места в общежитии", "source": "п.2",
             "keywords_all": ["общежит"], "keywords_any": ["свободн"]},
            {"id": "deps", "item": "Кафедры", "source": "IAAR", "keywords_any": ["кафедр"]},
        ]})
        cls.cfg = cfg
        cls.facts = crawl_site(cls.base + "/", cfg, today=TODAY)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_latest_date_found(self):
        self.assertEqual(self.facts["latest_date_on_site"], "2026-01-15")
        self.assertEqual(self.facts["copyright_years_in_footer"], [2000, 2024])

    def test_broken_link_with_referrer(self):
        broken = {b["url"]: b for b in self.facts["broken_links"]}
        self.assertIn(self.base + "/missing", broken)
        self.assertEqual(broken[self.base + "/missing"]["status"], 404)
        self.assertTrue(broken[self.base + "/missing"]["referrers"])

    def test_robots_and_documents_respected(self):
        requested = self.handler.requested
        self.assertNotIn("/private/x", requested)
        self.assertNotIn("/files/plan.pdf", requested)
        self.assertEqual(self.facts["documents_linked"], {"pdf": 1})
        self.assertEqual(self.facts["disallowed_by_robots"], 1)

    def test_thin_department_page_detected_despite_boilerplate(self):
        thin = {p["url"]: p for p in self.facts["thin_pages"]}
        self.assertIn(self.base + "/kafedra-istorii", thin)
        self.assertLess(thin[self.base + "/kafedra-istorii"]["unique_text_len"], 50)

    def test_insecure_ip_link_reported(self):
        hrefs = [i["href"] for i in self.facts["insecure_links"]]
        self.assertIn("http://10.0.0.5/bib/", hrefs)

    def test_conflicting_numbers_collected(self):
        contexts = " ".join(m["context"] for m in self.facts["number_mentions"])
        self.assertIn("10 000", contexts)
        self.assertIn("3600", contexts)
        self.assertIn("93%", contexts)
        self.assertIn("83,6%", contexts)

    def test_checklist_matching(self):
        items = {c["id"]: c for c in self.facts["checklist"]}
        self.assertEqual(items["dorm"]["pages_found"], 0, "о свободных местах нигде не написано")
        self.assertGreaterEqual(items["deps"]["pages_found"], 1)

    def test_kazakh_and_russian_dates(self):
        dates = extract_dates("2026 жылғы 5 қараша; 3 ноября 2026; 2026-10-01; 31.02.2026")
        self.assertIn(dt.date(2026, 11, 5), dates)
        self.assertIn(dt.date(2026, 11, 3), dates)
        self.assertIn(dt.date(2026, 10, 1), dates)
        self.assertEqual(len(dates), 3, "31.02.2026 — несуществующая дата, её быть не должно")


def _message(text, stop="end_turn"):
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": text}], "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 50}}


GOOD_RESULT = {
    "summary": "Сайт не обновляется с января.",
    "findings": [
        {"severity": "medium", "category": "противоречие", "urls": ["http://site.test/", "http://site.test/dorm"],
         "problem": "Разные цифры контингента", "evidence": "«более 10 000» и «3600»", "fix": "Указать одну цифру",
         "addressee": "Пресс-служба"},
        {"severity": "high", "category": "полнота", "urls": ["http://site.test/invented-page"],
         "problem": "Выдуманная страница", "evidence": "нет", "fix": "—", "addressee": "ИТ-отдел"},
    ],
    "checklist": [{"id": "dorm", "status": "не найдено", "comment": "нет публикации"},
                  {"id": "unknown", "status": "выполнено", "comment": "лишний пункт"}],
}
FACTS = [{"start_url": "http://site.test/", "pages": [{"url": "http://site.test/"}, {"url": "http://site.test/dorm"}],
          "broken_links": [], "insecure_links": [], "checklist": []}]


class AuditTest(unittest.TestCase):
    def setUp(self):
        self.cfg = _merge(DEFAULTS, {"targets": [], "checklist": [{"id": "dorm", "item": "x", "source": "y"}]})

    def test_validate_drops_ungrounded_findings(self):
        result, problems = validate(json.loads(json.dumps(GOOD_RESULT)), FACTS, self.cfg)
        self.assertEqual([f["problem"] for f in result["findings"]], ["Разные цифры контингента"])
        self.assertTrue(any("Выдуманная" in p for p in problems))
        self.assertEqual([c["id"] for c in result["checklist"]], ["dorm"])

    def _with_api(self, reply):
        try:
            import anthropic  # noqa: F401
        except ImportError:
            self.skipTest("пакет anthropic не установлен")
        server, handler = start_json_api(reply)
        env = {"ANTHROPIC_API_KEY": "test-key", "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_address[1]}"}
        return server, handler, env

    def test_api_request_shape_and_parsing(self):
        server, handler, env = self._with_api(_message(json.dumps(GOOD_RESULT, ensure_ascii=False)))
        try:
            with mock.patch.dict(os.environ, env):
                result = run_api(self.cfg, "system", "user facts")
        finally:
            server.shutdown()
        self.assertEqual(result["summary"], "Сайт не обновляется с января.")
        req = handler.captured[0]
        body = req["json"]
        self.assertTrue(req["path"].startswith("/v1/messages"))
        self.assertEqual(body["model"], "claude-opus-5-5")
        self.assertEqual(body["fallbacks"], "default")
        self.assertEqual(body["output_config"]["format"]["type"], "json_schema")
        self.assertEqual(body["output_config"]["effort"], "medium")
        headers = {k.lower(): v for k, v in req["headers"].items()}
        self.assertIn("server-side-fallback-2026-07-01", headers.get("anthropic-beta", ""))

    def test_api_without_credentials_gives_clear_error(self):
        try:
            import anthropic  # noqa: F401
        except ImportError:
            self.skipTest("пакет anthropic не установлен")
        clean = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        with mock.patch.dict(os.environ, clean, clear=True):
            with self.assertRaises(AuditError) as ctx:
                run_api(self.cfg, "s", "u")
        self.assertIn("не найден ключ", str(ctx.exception))

    def test_api_refusal_raises(self):
        server, _, env = self._with_api(_message("", stop="refusal"))
        try:
            with mock.patch.dict(os.environ, env), self.assertRaises(AuditError):
                run_api(self.cfg, "s", "u")
        finally:
            server.shutdown()

    def test_api_truncated_raises(self):
        server, _, env = self._with_api(_message("{\"summary\": ", stop="max_tokens"))
        try:
            with mock.patch.dict(os.environ, env), self.assertRaises(AuditError):
                run_api(self.cfg, "s", "u")
        finally:
            server.shutdown()


class WeeklyIngestTest(unittest.TestCase):
    def test_ingest_renders_report(self):
        from site_watchdog.weekly import cmd_audit
        tmp = Path(tempfile.mkdtemp())
        cfg = _merge(DEFAULTS, {"targets": [], "checklist": [{"id": "dorm", "item": "Свободные места", "source": "п.2"}],
                                "paths": {"reports": str(tmp / "r"), "state": str(tmp / "s"), "alerts": str(tmp / "a")}})
        cfg["_base_dir"] = str(tmp)
        (tmp / "r" / "crawl").mkdir(parents=True)
        facts = [dict(FACTS[0], site="site.test", start_error=None, pages_ok=2, pages_failed=0, limit_reached=False,
                      not_crawled_left_in_queue=0, robots="robots.txt учтён", latest_date_on_site="2026-01-15",
                      latest_date_url="http://site.test/", copyright_years_in_footer=[2024], thin_pages=[])]
        (tmp / "r" / "crawl" / "facts-latest.json").write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
        answer = tmp / "answer.json"
        answer.write_text(json.dumps(GOOD_RESULT, ensure_ascii=False), encoding="utf-8")
        code = cmd_audit(cfg, ingest=str(answer), now=dt.datetime(2026, 11, 10, 6, tzinfo=dt.timezone.utc), notify=False)
        self.assertEqual(code, 0)
        text = (tmp / "r" / "weekly-latest.md").read_text(encoding="utf-8")
        self.assertIn("Разные цифры контингента", text)
        self.assertNotIn("Выдуманная страница**", text, "непроверенное замечание не попадает в список правок")
        self.assertIn("«Выдуманная страница» отброшено", text, "но отказ виден в разделе ограничений")
        self.assertIn("| Свободные места | п.2 | не найдено |", text)


if __name__ == "__main__":
    unittest.main()
