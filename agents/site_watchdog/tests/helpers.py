"""Локальные стенды для тестов: тестовый центр сертификации, HTTPS/HTTP-серверы, заглушки API."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import socket
import socketserver
import ssl
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OPENSSL = shutil.which("openssl")


def _ts(moment: dt.datetime) -> str:
    return moment.strftime("%Y%m%d%H%M%SZ")


def _run(*args, cwd):
    subprocess.run([OPENSSL, *args], cwd=cwd, check=True, capture_output=True)


class TestPKI:
    """Тестовый УЦ и выпуск сертификатов с заданными датами через openssl."""

    __test__ = False                 # это помощник, а не набор тестов

    def __init__(self):
        if not OPENSSL:
            raise RuntimeError("openssl не найден")
        self.dir = Path(tempfile.mkdtemp(prefix="watchdog-pki-"))
        _run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem",
             "-subj", "/O=Test Watchdog CA/CN=Test Watchdog Root", "-days", "3650",
             "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
             cwd=self.dir)
        self.ca = str(self.dir / "ca.pem")

    def issue(self, name: str, san: list[str], not_before: dt.datetime, not_after: dt.datetime,
              self_signed: bool = False) -> tuple[str, str]:
        key, csr, crt = f"{name}.key", f"{name}.csr", f"{name}.pem"
        ext = self.dir / f"{name}.ext"
        ext.write_text("subjectAltName=" + ",".join(f"DNS:{s}" for s in san) + "\n", encoding="ascii")
        if self_signed:
            _run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt,
                 "-subj", f"/O=Self/CN={san[0]}", "-not_before", _ts(not_before), "-not_after", _ts(not_after),
                 "-addext", "subjectAltName=" + ",".join(f"DNS:{s}" for s in san), cwd=self.dir)
        else:
            _run("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", csr,
                 "-subj", f"/O=Test Org/CN={san[0]}", cwd=self.dir)
            _run("x509", "-req", "-in", csr, "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
                 "-out", crt, "-not_before", _ts(not_before), "-not_after", _ts(not_after),
                 "-extfile", ext.name, cwd=self.dir)
        return str(self.dir / crt), str(self.dir / key)

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class Routes(BaseHTTPRequestHandler):
    """Обработчик по таблице маршрутов: path -> (status, headers, body)."""

    routes: dict = {}
    requested: list = []

    def do_GET(self):  # noqa: N802
        self.requested.append(self.path)
        route = self.routes.get(self.path) or self.routes.get("*")
        if route is None:
            status, headers, body = 404, {"Content-Type": "text/html; charset=utf-8"}, "<h1>404</h1>"
        else:
            status, headers, body = route if not callable(route) else route(self)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def start_server(routes: dict, cert: tuple[str, str] | None = None):
    handler = type("H", (Routes,), {"routes": routes, "requested": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.handle_error = lambda request, address: None  # клиент мог закрыть соединение по тайм-ауту — это ожидаемо
    if cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*cert)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, handler


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class JsonCapture(BaseHTTPRequestHandler):
    """Заглушка JSON-API: запоминает запросы и отвечает заданным JSON."""

    captured: list = []
    reply: dict = {}

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        self.captured.append({"path": self.path, "headers": dict(self.headers), "json": json.loads(body or b"{}")})
        data = json.dumps(self.reply(self) if callable(self.reply) else self.reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def start_json_api(reply):
    handler = type("J", (JsonCapture,), {"captured": [], "reply": staticmethod(reply) if callable(reply) else reply})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, handler


class _SMTPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 test ESMTP\r\n")
        data_mode, lines = False, []
        while True:
            line = self.rfile.readline()
            if not line:
                break
            if data_mode:
                if line in (b".\r\n", b".\n"):
                    data_mode = False
                    self.server.messages.append(b"".join(lines).decode("utf-8", "replace"))
                    lines = []
                    self.wfile.write(b"250 OK\r\n")
                else:
                    lines.append(line)
                continue
            cmd = line.strip().upper()
            if cmd.startswith(b"EHLO") or cmd.startswith(b"HELO"):
                self.wfile.write(b"250-test\r\n250 8BITMIME\r\n")
            elif cmd.startswith(b"DATA"):
                data_mode = True
                self.wfile.write(b"354 go\r\n")
            elif cmd.startswith(b"QUIT"):
                self.wfile.write(b"221 bye\r\n")
                break
            else:
                self.wfile.write(b"250 OK\r\n")


def start_smtp():
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _SMTPHandler)
    server.messages = []
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
