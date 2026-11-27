"""Fakes for the pores tests: a local HTTP backend, a fake MCP server registry, an address rule, a built body.

No real network: every host a test names is answered by FakeRule, and every backend listens on loopback on a port
the system picks.
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import unittest
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from org_helpers import FakeFence, fast_settings, make_project, temp_dir

from core.errors import ToolRefused
from core.install import birth
from core.mcp_client import ServerSpec, write_servers
from core.pores import Pores, write_backends
from core.settings import Paths, Settings, write_permission
from core.snapshot import BodyRepo, resolve_git
from core.vitals import SizeLedger

FAKE_MCP = Path(__file__).resolve().parent / "org_fake_mcp.py"
Reply = tuple[int, dict[str, str], bytes]
Route = Callable[[str, bytes], Reply]


def json_reply(value: object, status: int = 200) -> Reply:
    return status, {"Content-Type": "application/json"}, json.dumps(value).encode("utf-8")


class FakeWeb:
    """A loopback HTTP server: routes map a path (without query) to a function of (full path, body) -> reply."""

    def __init__(self, test: unittest.TestCase, routes: dict[str, Route]) -> None:
        self.routes = routes
        self.requests: list[tuple[str, str, bytes]] = []
        web = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                web.requests.append((self.command, self.path, body))
                route = web.routes.get(self.path.split("?")[0])
                status, headers, data = route(self.path, body) if route else (404, {"Content-Type": "application/json"}, b'{"detail": "Not Found"}')
                self.send_response(status)
                for name, value in (headers | {"Content-Length": str(len(data))}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = _serve

            def log_message(self, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)


class FakeRule:
    """The injectable address rule: names map to addresses; anything else is refused like the real rule would.
    A name in later answers its first lookup from names and every later one from later (a DNS answer that
    changes between the core's check and the backend's own lookup)."""

    def __init__(self, names: dict[str, list[str]] | None = None) -> None:
        self.names = names or {}
        self.later: dict[str, list[str]] = {}
        self.asked: list[tuple[str, bool]] = []

    def __call__(self, host: str, port: int, lan: bool) -> list[str]:
        seen = sum(1 for asked, _ in self.asked if asked == host)
        self.asked.append((host, lan))
        if seen and host in self.later:
            return self.later[host]
        if host not in self.names:
            raise ToolRefused(f"{host} is refused by the test rule")
        return self.names[host]


class PoresCase(unittest.TestCase):
    """A born body and the settings and ledger a Pores needs."""

    def setUp(self) -> None:
        self.root = temp_dir(self) / "proj"
        self.paths: Paths = make_project(self.root)
        self.paths.state.mkdir()
        birth(self.paths, BodyRepo(resolve_git("git"), self.paths.body_git, self.paths.body))
        self.settings: Settings = fast_settings(self.paths)
        self.body = self.paths.body
        self.sizes = SizeLedger(self.body)
        self.rule = FakeRule({"example.com": ["93.184.215.14"]})
        self.mcp_log = self.root / "mcp_calls.jsonl"
        self.opened: list[Pores] = []

    def tearDown(self) -> None:
        for pores in self.opened:
            pores.close()

    def switch(self, name: str, value: str) -> None:
        write_permission(self.paths.permissions, name, value)

    def backends(self, **roles: str) -> None:
        write_backends(self.paths.web_backends, roles)

    def servers(self, **modes: str) -> None:
        write_servers(self.paths.mcp_servers, [
            ServerSpec(name, sys.executable, (str(FAKE_MCP), mode, str(self.mcp_log))) for name, mode in modes.items()
        ])

    def pores(self, settings: Settings | None = None, **kwargs: object) -> Pores:
        made = Pores(self.paths, settings or self.settings, FakeFence(), self.sizes, address_rule=self.rule, **kwargs)  # type: ignore[arg-type]
        self.opened.append(made)
        return made

    def mcp_calls(self) -> list[dict[str, object]]:
        if not self.mcp_log.is_file():
            return []
        return [json.loads(line) for line in self.mcp_log.read_text(encoding="utf-8").splitlines() if line.strip()]


def within(limit_s: float, work: Callable[[], str]) -> str:
    """work's answer, or a failure naming the hang when it is still running after limit_s."""
    answer: list[str] = []
    worker = threading.Thread(target=lambda: answer.append(work()), daemon=True)
    worker.start()
    worker.join(limit_s)
    if worker.is_alive():
        raise AssertionError(f"still running after {limit_s} s: a slow drip held the read past its deadline")
    return answer[0]


def drip_server(test: unittest.TestCase, head: bytes, interval_s: float) -> int:
    """A loopback server that sends head at once, then one byte every interval_s, forever."""
    listener = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=drip, args=(connection,), daemon=True).start()

    def drip(connection: socket.socket) -> None:
        with connection:
            connection.recv(65536)
            connection.sendall(head)
            while not stop.is_set():
                try:
                    connection.sendall(b"x")
                except OSError:
                    return
                time.sleep(interval_s)

    threading.Thread(target=serve, daemon=True).start()
    test.addCleanup(listener.close)
    test.addCleanup(stop.set)
    return listener.getsockname()[1]
