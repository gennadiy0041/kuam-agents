"""Отрисовка страниц: одна и та же для сервера и для статической демонстрации."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..contract import DATA_CLASSES, DRAFT_KINDS
from ..export import cell_text
from ..tables import number, plural

HERE = Path(__file__).resolve().parent
SEVERITY = {"high": "Срочно", "medium": "Важно", "low": "Можно позже", "info": "К сведению"}
STATUS = {"running": "Работает", "done": "Готово", "failed": "Не выполнено"}
DRAFT_STATUS = {"pending": "Ждёт решения", "approved": "Утверждено", "rejected": "Отклонено"}
EVENTS = {
    "login": "Вход", "login_failed": "Неудачный вход", "run_started": "Запуск агента", "run_finished": "Агент закончил",
    "run_failed": "Запуск не выполнен", "run_deleted": "Запуск удалён", "file_downloaded": "Скачан файл",
    "draft_approved": "Черновик утверждён", "draft_rejected": "Черновик отклонён", "ai_call": "Обращение к ИИ",
    "ai_failed": "ИИ не ответил", "ai_skipped": "ИИ пропущен", "watch_rejected": "Файл в папке не подошёл",
    "app_action": "Действие на странице агента", "finding_wrong": "Замечание отмечено неверным",
    "finding_restored": "Отметка «неверно» снята", "inbox_cleaned": "Удалён старый файл из папки",
}
FIELDS = {
    "seconds": "секунд", "findings": "замечаний", "drafts": "черновиков", "demo": "показ", "files": "файлов",
    "file": "файл", "draft": "черновик", "edited": "текст изменён", "reason": "причина", "task": "задача",
    "finding": "замечание", "model": "модель", "chars": "символов", "masked": "скрыто", "action": "действие",
}
ROWS_ON_PAGE = 60


def when(value: str | None) -> str:
    if not value:
        return ""
    return dt.datetime.fromisoformat(value).strftime("%d.%m.%Y, %H:%M")


def details(data: dict) -> str:
    parts = []
    for key, value in data.items():
        if isinstance(value, bool):
            value = "да" if value else "нет"
        if isinstance(value, dict):
            value = ", ".join(f"{k} {v}" for k, v in value.items()) or "ничего"
        parts.append(f"{FIELDS.get(key, key)}: {value}")
    return "; ".join(parts)


def cell(value) -> str:
    return number(value) if isinstance(value, int) and abs(value) >= 10000 else cell_text(value)


def notable(bars: list[dict], count: int) -> list[dict]:
    """Для слайда: если столбцы не помещаются, остаются те, что требуют внимания, в исходном порядке."""
    chosen = sorted(range(len(bars)), key=lambda i: (bars[i]["tone"] not in ("bad", "warn"), i))[:count]
    return [bars[i] for i in sorted(chosen)]


def needed(inputs) -> str:
    """Для слайда: какие файлы принести. Необязательные перед обязательным заменяют друг друга, поэтому их тоже называем."""
    last = max((i for i, spec in enumerate(inputs) if spec.required), default=-1)
    return "; ".join(spec.title for spec in inputs[:last + 1]) or "; либо ".join(spec.title for spec in inputs[:2])


class View:
    def __init__(self, agents: dict):
        self.agents = agents
        self.env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]),
                               trim_blocks=True, lstrip_blocks=True)
        self.env.filters.update(when=when, details=details, cell=cell, notable=notable, needed=needed)
        self.env.tests["number"] = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
        self.env.globals.update(SEVERITY=SEVERITY, STATUS=STATUS, DRAFT_STATUS=DRAFT_STATUS, KINDS=DRAFT_KINDS,
                                DATA=DATA_CLASSES, plural=plural, ROWS=ROWS_ON_PAGE)

    def render(self, template: str, static: bool = False, extra_folder: Path | None = None, **context) -> str:
        env = self.env
        if extra_folder:
            env = self.env.overlay(loader=FileSystemLoader([extra_folder, HERE / "templates"]))
        return env.get_template(template).render(static=static, u=_static_url if static else _live_url, **context)

    def page(self, request, template: str, user=None, status: int = 200, **context):
        from fastapi.responses import HTMLResponse
        return HTMLResponse(self.render(template, user=user, path=request.url.path, **context), status_code=status)

    def error(self, request, status: int, text: str):
        return self.page(request, "error.html", status=status, code=status, text=text)


def _live_url(kind: str, *parts) -> str:
    from urllib.parse import quote
    p = [quote(str(x)) for x in parts]
    return {
        "home": "/", "journal": "/journal", "static": f"/static/{'/'.join(p)}", "agent": f"/agents/{'/'.join(p)}",
        "passport": f"/agents/{'/'.join(p)}/passport", "draft": f"/drafts/{'/'.join(p)}/docx", "run": f"/runs/{'/'.join(p)}", "file": f"/runs/{p[0]}/files/{p[-1]}" if len(p) > 1 else "",
    }[kind]


def _static_url(kind: str, *parts) -> str:
    """Адреса для статической демонстрации: вместо номера запуска в file передаётся ключ агента."""
    from urllib.parse import quote
    p = [quote(str(x)) for x in parts]
    return {
        "home": "index.html", "journal": "index.html", "static": f"static/{'/'.join(p)}",
        "agent": f"{p[0]}.html" if p else "", "run": f"{p[0]}.html" if p else "",
        "file": f"files/{p[0]}/{p[-1]}" if len(p) > 1 else "",
        "passport": f"files/{p[0]}/passport.docx" if p else "",
    }[kind]
