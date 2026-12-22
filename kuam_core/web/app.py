"""Веб-панель: список агентов, запуск на файлах, результат, утверждение черновиков, журнал."""

from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as ServerError

from ..auth import SESSION_SECONDS, Auth, User
from .. import passport
from ..contract import InputError
from ..export import save_docx
from ..runner import Runner, _unique, safe_name
from ..store import now
from .view import EVENTS, View

HERE = Path(__file__).resolve().parent
COOKIE = "kuam_session"
MAX_UPLOAD, MAX_FILES = 60 * 1024 * 1024, 200
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                               "frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class Services:
    """То, что ядро даёт собственным страницам агентов."""

    def __init__(self, runner: Runner, auth: Auth, view: View):
        self.runner, self.auth, self.view = runner, auth, view

    def user(self, request: Request, key: str = "", admin: bool = False) -> User:
        user = self.auth.user(request.cookies.get(COOKIE))
        if user is None:
            raise HTTPException(401)
        if (key and not user.can(key)) or (admin and not user.admin):
            raise HTTPException(403)
        return user


def create_app(runner: Runner, watch_seconds: int = 0, keep_days: int = 0) -> FastAPI:
    auth, view = Auth(runner.data_dir), View(runner.agents)
    services = Services(runner, auth, view)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        runner.store.fail_unfinished()
        if watch_seconds:
            threading.Thread(target=runner.watch, args=(watch_seconds, keep_days), daemon=True).start()
        yield
        runner.close()

    app = FastAPI(title="ИИ-агенты КУАМ", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            if urlsplit(origin).netloc != request.headers.get("host"):
                return view.error(request, 403, "Запрос пришёл с другого сайта и отклонён.")
            length = request.headers.get("content-length", "")
            if not length.isdigit() or int(length) > MAX_UPLOAD:
                return view.error(request, 413, "Файлы больше 60 МБ. Разделите выгрузку на части.")
        response = await call_next(request)
        for name, value in HEADERS.items():
            if not (name == "Cache-Control" and request.url.path.startswith("/static/")):
                response.headers.setdefault(name, value)
        return response

    @app.exception_handler(ServerError)
    async def on_http_error(request: Request, exc: ServerError):
        if exc.status_code == 401:                 # после входа отправленную форму не повторить: открываем главную
            return RedirectResponse(f"/login?next={quote(request.url.path if request.method == 'GET' else '/')}", 303)
        text = {403: "У вашей учётной записи нет доступа к этому разделу.", 404: "Такой страницы нет.",
                405: "Такой страницы нет."}.get(exc.status_code)
        if not isinstance(exc, HTTPException):     # отказ самого веб-сервера, а не панели: его текст на английском
            text = text or f"Форма не принята. За один раз можно передать не больше {MAX_FILES} файлов."
        return view.error(request, exc.status_code, text or str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def on_wrong_address(request: Request, _):
        return view.error(request, 404, "Такой страницы нет.")

    # ---------- вход ----------
    @app.get("/login")
    def login_page(request: Request, next: str = "/"):
        return view.page(request, "login.html", next=_local(next), failed=False)

    @app.post("/login")
    async def login(request: Request):
        form = await request.form()
        name, target = str(form.get("login", ""))[:100], _local(str(form.get("next", "/")))
        cookie = auth.login(name, str(form.get("password", ""))[:200])
        runner.store.log("login" if cookie else "login_failed", name if cookie else "неизвестный")
        if not cookie:
            return view.page(request, "login.html", status=401, next=target, failed=True)
        response = RedirectResponse(target, 303)
        response.set_cookie(COOKIE, cookie, max_age=SESSION_SECONDS, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https")
        return response

    @app.post("/logout")
    def logout():
        response = RedirectResponse("/login", 303)
        response.delete_cookie(COOKIE)
        return response

    # ---------- агенты ----------
    @app.get("/")
    def home(request: Request):
        user = services.user(request)
        visible = [a for a in runner.agents.values() if user.can(a.manifest.key)]
        last = {a.manifest.key: next(iter(runner.store.runs(a.manifest.key, 1)), None) for a in visible}
        return view.page(request, "home.html", user, agents=visible, last=last,
                         pending=runner.store.pending_counts(), broken=runner.broken if user.admin else [])

    @app.get("/agents/{key}")
    def agent_page(request: Request, key: str):
        return _agent_page(request, services.user(request, key), _agent(runner, key))

    def _agent_page(request: Request, user: User, agent, error: str = "", status: int = 200):
        key = agent.manifest.key
        return view.page(request, "agent.html", user, status=status, agent=agent, m=agent.manifest, error=error,
                         runs=runner.store.runs(key), has_app=key in with_pages, wrong=runner.store.wrong_count(key))

    @app.get("/agents/{key}/passport")
    def passport_file(request: Request, key: str):
        services.user(request, key)
        m = _agent(runner, key).manifest
        folder = runner.data_dir / "passports"
        folder.mkdir(exist_ok=True)
        name = f"Паспорт ИИ-системы — {m.name_ru}.docx"
        return FileResponse(passport.build(m, folder / f"{key}.docx", now().date()), filename=name)

    @app.post("/agents/{key}/demo")
    def demo(request: Request, key: str):
        user = services.user(request, key)
        _agent(runner, key)
        return RedirectResponse(f"/runs/{runner.demo(key, user.login, wait=False)}", 303)

    @app.post("/agents/{key}/run")
    async def run(request: Request, key: str):
        user, agent = services.user(request, key), _agent(runner, key)
        form = await request.form(max_files=MAX_FILES)
        run_id, folder = runner.prepare()
        files: dict[str, list[Path]] = {}
        for spec in agent.manifest.inputs:
            for upload in form.getlist(f"file_{spec.key}"):
                if getattr(upload, "filename", ""):
                    path = _unique(folder / "in", agent, spec.key, upload.filename)
                    path.write_bytes(await upload.read())
                    files.setdefault(spec.key, []).append(path)
        params = {p.key: str(form.get(f"param_{p.key}", "")) for p in agent.manifest.params}
        try:
            runner.start(run_id, key, files, params, user.login)
        except InputError as exc:
            return _agent_page(request, user, agent, str(exc), 422)
        return RedirectResponse(f"/runs/{run_id}", 303)

    # ---------- результаты ----------
    def _run(request: Request, run_id: str) -> tuple[User, dict]:
        user = services.user(request)
        try:
            runner.run_dir(run_id)
        except ValueError:
            raise HTTPException(404) from None
        found = runner.store.run(run_id)
        if not found or found["agent"] not in runner.agents:
            raise HTTPException(404)
        if not user.can(found["agent"]):
            raise HTTPException(403)
        return user, found

    @app.get("/runs/{run_id}")
    def run_page(request: Request, run_id: str):
        user, found = _run(request, run_id)
        return view.page(request, "run.html", user, run=found, m=runner.agents[found["agent"]].manifest,
                         r=runner.result(run_id), drafts=runner.store.drafts(run_id), wrong=runner.store.wrong(run_id))

    @app.post("/runs/{run_id}/findings/{number}")
    async def mark(request: Request, run_id: str, number: int):
        """Сотрудник отмечает неверное замечание: так видно, насколько агенту можно верить."""
        user, found = _run(request, run_id)
        if not 0 <= number < len((runner.result(run_id) or {}).get("findings", [])):
            raise HTTPException(404)
        is_wrong = (await request.form()).get("wrong") == "1"
        runner.store.mark_wrong(run_id, number, found["agent"], user.login, is_wrong)
        runner.store.log("finding_wrong" if is_wrong else "finding_restored", user.login, found["agent"], run_id,
                         {"finding": number + 1})
        return RedirectResponse(f"/runs/{run_id}#finding-{number}", 303)

    @app.get("/runs/{run_id}/files/{name}")
    def download(request: Request, run_id: str, name: str):
        user, found = _run(request, run_id)
        result = runner.result(run_id) or {}
        path = runner.run_dir(run_id) / "out" / name
        if name not in result.get("files", []) or not path.is_file():
            raise HTTPException(404)
        if name in result.get("restricted", []) and not user.confidential:
            raise HTTPException(403)
        runner.store.log("file_downloaded", user.login, found["agent"], run_id, {"file": name})
        return FileResponse(path, filename=name)

    @app.post("/runs/{run_id}/delete")
    def delete(request: Request, run_id: str):
        user, found = _run(request, run_id)
        if found["status"] == "running":
            raise HTTPException(409, "Агент ещё работает. Удалить запуск можно после завершения.")
        runner.delete(run_id, user.login)
        return RedirectResponse(f"/agents/{found['agent']}", 303)

    @app.post("/drafts/{draft_id}")
    async def decide(request: Request, draft_id: int):
        form = await request.form()
        draft = runner.store.draft(draft_id)
        if draft is None:
            raise HTTPException(404)
        user = services.user(request, draft["agent"])
        action = form.get("action")
        if action not in ("approve", "reject"):
            raise HTTPException(400, "Не указано решение.")
        body = str(form.get("body", "")).replace("\r\n", "\n").strip()[:20000]
        done = runner.store.decide(draft_id, action == "approve", user.login, body, str(form.get("comment", ""))[:1000])
        if done:
            runner.store.log(f"draft_{done['status']}", user.login, draft["agent"], draft["run_id"],
                             {"draft": draft_id, "edited": done["final_body"] != done["body"]})
        return RedirectResponse(f"/runs/{draft['run_id']}#draft-{draft_id}", 303)

    @app.get("/drafts/{draft_id}/docx")
    def draft_file(request: Request, draft_id: int):
        """Утверждённый текст с правками сотрудника: файлы агента созданы до решения и правок не содержат."""
        draft = runner.store.draft(draft_id)
        if draft is None or draft["status"] != "approved":
            raise HTTPException(404)
        user = services.user(request, draft["agent"])
        path = runner.run_dir(draft["run_id"]) / f"draft-{draft_id}.docx"
        save_docx(path, draft["title"], [("", (draft["final_body"] or draft["body"]).split("\n"))])
        name = safe_name(f"{draft['title'][:80]}.docx")
        runner.store.log("file_downloaded", user.login, draft["agent"], draft["run_id"], {"file": name})
        return FileResponse(path, filename=name)

    @app.get("/journal")
    def journal(request: Request):
        user = services.user(request, admin=True)
        return view.page(request, "journal.html", user, rows=runner.store.journal(300), events=EVENTS,
                         broken=runner.store.verify_journal() or runner.broken_anchor())

    # ---------- собственные страницы агентов ----------
    with_pages = set()
    for key, agent in runner.agents.items():
        router = agent.router(services)
        if router is not None:
            app.include_router(router, prefix=f"/agents/{key}/app")
            with_pages.add(key)
    return app


def _agent(runner: Runner, key: str):
    if key not in runner.agents:
        raise HTTPException(404)
    return runner.agents[key]


def _local(target: str) -> str:
    """Адрес возврата после входа: только внутри панели."""
    return target if target.startswith("/") and not target.startswith(("//", "/\\")) else "/"
