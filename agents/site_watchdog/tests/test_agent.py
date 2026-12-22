"""Тесты подключения сторожа к панели. Сами проверки покрыты остальными файлами этой папки."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agents.site_watchdog import agent as module
from agents.site_watchdog import demo
from kuam_core.contract import InputError
from kuam_core.runner import temp_runner

HEAD = "Название;Адрес;Важность;Ответственный\n"


def table(text: str) -> Path:
    path = Path(tempfile.mkdtemp()) / "адреса.csv"
    path.write_text(HEAD + text, encoding="utf-8")
    return path


class SiteWatchdogAgentTest(unittest.TestCase):
    def setUp(self):
        self.runner = temp_runner({"site_watchdog": module.AGENT})
        self.addCleanup(self.runner.close)

    def test_demo(self):
        result = self.runner.result(self.runner.demo("site_watchdog", "тест"))
        self.assertEqual([m["value"] for m in result["metrics"]], ["3", "2", "3", "1"])
        self.assertIn("Почта сотрудников", str(result["tables"][0]["rows"]))
        self.assertIn("Восстановлено", result["notes"][0])
        titles = [f["title"] for f in result["findings"]]
        self.assertTrue(any("сертификат истёк" in t for t in titles))
        self.assertTrue(any("ошибкой 502" in t for t in titles))
        self.assertEqual(result["files"], ["Состояние сайтов.xlsx"])

    def run_real(self, moments):
        """Рабочий запуск с подменённой сетью: память между запусками общая."""
        path, results = table("Почта;https://mail.university.example/;высокая;IT-отдел\n"), []
        original = module.run_checks
        for moment in moments:
            with mock.patch.object(module, "run_checks", lambda cfg, now, m=moment: original(cfg, m, *demo.network(m))), \
                    mock.patch.object(module, "tcp_reachable", return_value=True):
                run_id, folder = self.runner.prepare()
                self.runner.start(run_id, "site_watchdog", {"targets": [path]}, {}, "тест", wait=True)
            results.append(self.runner.result(run_id))
        return results

    def test_known_problem_is_not_repeated_every_hour(self):
        before = demo.NOW - module.dt.timedelta(hours=1)
        first, second, third = self.run_real([before, before, demo.NOW])
        self.assertEqual((len(first["findings"]), len(first["drafts"])), (1, 1))
        self.assertEqual((len(second["findings"]), len(second["drafts"])), (1, 0), "поручение уже выдано")
        self.assertEqual((len(third["findings"]), len(third["drafts"])), (0, 0))
        self.assertIn("Восстановлено", third["notes"][0])

    def test_no_connection_keeps_state(self):
        before = demo.NOW - module.dt.timedelta(hours=1)
        original = module.run_checks
        path = table("Почта;https://mail.university.example/;высокая;IT-отдел\n")
        with mock.patch.object(module, "run_checks", lambda cfg, now: original(cfg, before, *demo.network(before))), \
                mock.patch.object(module, "tcp_reachable", return_value=False):
            run_id, _ = self.runner.prepare()
            self.runner.start(run_id, "site_watchdog", {"targets": [path]}, {}, "тест", wait=True)
        self.assertIn("нет связи", self.runner.store.run(run_id)["error"])
        self.assertFalse((self.runner.state_dir("site_watchdog") / "state.json").exists())

    def test_bad_rows_are_explained(self):
        cases = {"Сайт;kuam;;\n": "должен начинаться", "Сайт;ftp://a.kz;;\n": "должен начинаться",
                 "Сайт;https://a.kz:99999;;\n": "должен начинаться", "Сайт;https://a.kz;срочная;\n": "важность",
                 "Сайт;https://a.kz;;\nСайт;https://b.kz;;\n": "повторяется", ";https://a.kz;;\n": "пустое"}
        for text, message in cases.items():
            with self.subTest(text), self.assertRaisesRegex(InputError, message):
                module.read_targets(table(text))

    def test_defaults(self):
        target = module.read_targets(table("Сайт;https://a.kz/;;\n"))[0]
        self.assertEqual((target["importance"], target["owner"], target["row"]), ("normal", "IT-отдел", 2))


if __name__ == "__main__":
    unittest.main()
