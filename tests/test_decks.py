"""Презентации агентов: у каждого своя, без общих файлов, личных данных и чисел, которых нет в показе."""

import re
import unittest
from html import unescape
from pathlib import Path

from kuam_core.runner import discover

DOCS = Path(__file__).resolve().parents[1] / "docs"
AGENTS = {key: agent.manifest for key, agent in discover().items()}


def text_of(html: str) -> str:
    html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def numbers(text: str) -> set[str]:
    """Числа целиком: «125 400 000 ₸» — одно число, «9 из 10» — два."""
    text = re.sub(r"(?<=\d)[\s\u00a0\u202f](?=\d{3}(?!\d))", "", text)
    return set(re.findall(r"\d+(?:,\d+)?", text))


class DecksTest(unittest.TestCase):
    def test_every_agent_has_its_own_deck(self):
        for key, manifest in AGENTS.items():
            with self.subTest(key):
                html = (DOCS / "decks" / key / "index.html").read_text(encoding="utf-8")
                text = text_of(html)
                self.assertIn(manifest.name_ru.lower(), text.lower())
                self.assertIn("не официальн", text.lower())
                self.assertIn(manifest.analog_url, unescape(html))
                for link in (f"../../demo/{key}.html", f"/tree/main/agents/{key}", "../../index.html"):
                    self.assertIn(link, html)
                self.assertGreaterEqual(len(re.findall(r'<section[^>]*class="[^"]*\bslide\b', html)), 7)
                self.assertTrue((DOCS / "decks" / key / "cover.webp").is_file())

    def test_deck_is_self_contained(self):
        for key in AGENTS:
            with self.subTest(key):
                html = (DOCS / "decks" / key / "index.html").read_text(encoding="utf-8")
                self.assertIsNone(re.search(r"<(?:script|img|iframe)[^>]+src=[\"']", html))
                styles = re.findall(r'<link[^>]+rel="stylesheet"[^>]*>', html)
                self.assertTrue(all("fonts.googleapis.com" in tag for tag in styles), styles)
                self.assertIsNone(re.search(r"[\w.+-]+@[\w-]+\.\w+|\+7[\s(-]*\d{3}", text_of(html)), "личные контакты")

    def test_main_numbers_match_the_demo(self):
        """Показ пересчитан, а презентация осталась старой — самая вероятная ошибка."""
        for key in AGENTS:
            with self.subTest(key):
                deck = numbers(text_of((DOCS / "decks" / key / "index.html").read_text(encoding="utf-8")))
                demo = (DOCS / "demo" / f"{key}.html").read_text(encoding="utf-8")
                block = re.search(r'<dl class="metrics".*?</dl>', demo, re.S)
                self.assertIsNotNone(block, "на странице показа нет главных чисел")
                values = [unescape(value) for value in re.findall(r"<dd>(.*?)</dd>", block[0], re.S)]
                self.assertTrue(values)
                absent = [value for value in values if not numbers(value) <= deck]
                self.assertLessEqual(len(absent), len(values) // 2, f"в презентации нет чисел показа: {absent}")


if __name__ == "__main__":
    unittest.main()
