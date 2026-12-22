"""Условный банк по дисциплине «Информационно-коммуникационные технологии»: 40 вопросов и 120 работ без имён.

Вопросы лежат в demo_bank.csv, ошибки в них заложены заранее. Ответы придуманы: их рассчитывает функция ниже.
"""

from __future__ import annotations

import csv
import datetime as dt
import math
import random
from pathlib import Path

from kuam_core.contract import Table
from kuam_core.export import save_xlsx

TODAY = dt.date(2027, 1, 11)
SUBJECT = "Информационно-коммуникационные технологии"
WORKS = 120
ASKED = 38                                       # вопросы 39 и 40 новые, на прошлом экзамене их не было
PLAN = [["Устройство компьютера", 8], ["Операционная система и файлы", 8], ["Сети и интернет", 8],
        ["Электронные таблицы", 7], ["Информационная безопасность", 8], ["Итого", 39]]
TRUTH = {7: "C", 15: "C", 20: "C", 32: "E"}      # верный ответ там, где ключ пустой или указан неверно
EASY, FLAT = 4, 38                               # вопрос, который знают все, и двусмысленный вопрос
LURE = {20: "A", 32: "B"}                        # на что попадается тот, кто не знает ответа


def bank() -> list[list[str]]:
    with open(Path(__file__).with_name("demo_bank.csv"), encoding="utf-8-sig", newline="") as fh:
        return list(csv.reader(fh, delimiter=";"))


def answers() -> list[list]:
    """Чем лучше подготовлена работа, тем чаще в ней верный ответ. Числа случайные, но всегда одни и те же."""
    dice, rows = random.Random(36), []
    questions = [(int(r[0]), r[2:7], TRUTH.get(int(r[0]), r[7].replace("С", "C"))) for r in bank()[1:ASKED + 1]]
    hardness = {n: -1.6 + 2.2 * dice.random() for n, _, _ in questions}
    for number in range(1, WORKS + 1):
        level = sum(dice.random() for _ in range(12)) - 6                      # примерно нормальное распределение
        row: list = [f"П-{number:03d}"]
        for n, options, right in questions:
            chance = 0.12 + 0.88 / (1 + math.exp(-1.1 * (level - hardness[n])))
            chance = 0.97 if n == EASY else 0.36 if n == FLAT else chance
            wrong = [letter for letter, text in zip("ABCDE", options) if text and letter != right]
            wrong += [LURE[n]] * 4 if n in LURE else wrong[:2]                 # одни ошибки встречаются чаще других
            roll, pick = dice.random(), dice.random()
            row.append(right if roll < chance else "" if roll > 0.995 else wrong[int(pick * len(wrong))])
        rows.append(row)
    return rows


def files(folder: Path) -> dict[str, list[Path]]:
    head, *rows = bank()
    rows = [[int(r[0]), *r[1:]] for r in rows]
    tables = {
        "bank": Table("Банк заданий ИКТ", head, rows),
        "answers": Table("Ответы экзамена, осень 2026", ["Номер попытки", *range(1, ASKED + 1)], answers()),
        "plan": Table("План банка ИКТ", ["Тема", "Сколько заданий нужно"], PLAN),
    }
    return {key: [save_xlsx(folder / f"{table.title}.xlsx", [table])] for key, table in tables.items()}
