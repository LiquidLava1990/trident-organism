"""Dashboard review fixes: Host check on every request (R6, DNS rebinding), body NITs, loopback-only host,
and the one Settings page that renders every option (DESIGN.md section 11)."""

from __future__ import annotations

import html
import json
import re
import socket
import unittest

from org_helpers import ScriptedClient, make_runner

from core.dashboard import Dashboard, render_settings
from core.errors import ConfigError
from core.owner_key import OWNER_COOKIE
from core.settings import OPTION_GROUPS, OPTION_SPECS, READ_ONLY_GROUPS, is_read_only, read_options, read_permissions


def raw_request(port: int, text: bytes) -> tuple[int, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(text)
        data = b""
        while chunk := sock.recv(65536):
            data += chunk
    status = int(data.split(b" ", 2)[1]) if data.startswith(b"HTTP/") else 0
    return status, data


def owner_cookie_line(board: Dashboard) -> str:
    """The request header line that carries the owner key (core.owner_key), as the owner's browser sends it."""
    return f"Cookie: {OWNER_COOKIE}={board.owner_key}\r\n"


class DashboardTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = make_runner(self, ScriptedClient())
        self.org = self.runner.org
        self.board = Dashboard(self.org, port=0)
        self.board.start()
        self.addCleanup(self.board.stop)
        self.host = f"127.0.0.1:{self.board.port}"
        self.origin = f"http://{self.host}"
        self.cookie = owner_cookie_line(self.board)

    def get(self, path: str, host: str | None = None) -> tuple[int, bytes]:
        return raw_request(self.board.port, f"GET {path} HTTP/1.1\r\nHost: {host or self.host}\r\n{self.cookie}Connection: close\r\n\r\n".encode())

    def post(self, path: str, body: object, length: str | None = None) -> tuple[int, bytes]:
        data = json.dumps(body).encode()
        head = (f"POST {path} HTTP/1.1\r\nHost: {self.host}\r\nOrigin: {self.origin}\r\nContent-Type: application/json\r\n"
                f"X-Organism-Token: {self.board.token}\r\n{self.cookie}"
                f"Content-Length: {length if length is not None else len(data)}\r\nConnection: close\r\n\r\n")
        return raw_request(self.board.port, head.encode() + data)


class HostCheckTests(DashboardTestBase):
    def test_get_routes_refuse_a_foreign_host(self) -> None:
        for path in ("/", "/api/status", "/settings", "/journal", "/api/journal", "/api/outbox?name=x", "/nowhere"):
            self.assertEqual(self.get(path, host=f"evil.example:{self.board.port}")[0], 403, path)
            self.assertEqual(self.get(path, host="evil.example")[0], 403, path)
        status, data = self.get("/api/status", host=f"evil.example:{self.board.port}")
        self.assertNotIn(b"objective", data)

    def test_own_hosts_are_served(self) -> None:
        self.assertEqual(self.get("/api/status")[0], 200)
        self.assertEqual(self.get("/", host=f"localhost:{self.board.port}")[0], 200)

    def test_missing_host_and_other_methods_are_refused(self) -> None:
        status, _ = raw_request(self.board.port, b"GET /api/status HTTP/1.0\r\n\r\n")
        self.assertEqual(status, 403)
        status, _ = raw_request(self.board.port, f"DELETE /api/status HTTP/1.1\r\nHost: evil.example\r\nConnection: close\r\n\r\n".encode())
        self.assertEqual(status, 403)


class BodyLimitTests(DashboardTestBase):
    def test_negative_or_bad_content_length_is_refused(self) -> None:
        self.assertEqual(self.post("/api/pause", {}, length="-1")[0], 400)
        self.assertEqual(self.post("/api/pause", {}, length="ten")[0], 400)
        self.assertFalse(self.org.paths.stop_flag.exists())

    def test_oversized_body_is_refused_without_reading_it(self) -> None:
        self.assertEqual(self.post("/api/chat", {"text": "x"}, length=str(10_000_000))[0], 413)


class LoopbackHostTests(unittest.TestCase):
    def test_a_non_loopback_host_setting_is_refused(self) -> None:
        runner = make_runner(self, ScriptedClient(), settings_sections={"dashboard": {"host": "0.0.0.0", "port": 0}})
        with self.assertRaises(ConfigError) as caught:
            Dashboard(runner.org, port=0)
        self.assertIn("loopback", str(caught.exception))


class SettingsPageTests(DashboardTestBase):
    def test_settings_page_renders_every_option_key(self) -> None:
        status, data = self.get("/settings")
        self.assertEqual(status, 200)
        page = data.decode("utf-8")
        for name in OPTION_SPECS:
            self.assertIn(f'data-opt="{name}"', page, f"option {name} is not on the Settings page")
            if not is_read_only(name):  # read-only rows (Machine) are rendered with their value and no reset
                self.assertIn(f'data-reset="{name}"', page, f"option {name} has no Reset to default")

    def test_groups_come_in_the_owner_order_with_one_save_each(self) -> None:
        page = render_settings(self.org)
        positions = [page.find(f'<h2>{group}</h2>') for group in OPTION_GROUPS]
        self.assertTrue(all(position >= 0 for position in positions), positions)
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(page.count('class="save"'), len(OPTION_GROUPS) - 1 - len(READ_ONLY_GROUPS))  # Wall has its own controls

    def test_limits_rows_show_live_use(self) -> None:
        self.org.vitals_log.append({"size_bytes": {"body": 1, "self": 2, "memory": 3_500_000_000, "downloads": 0},
                                    "size_percent": {"memory": 7.0}, "ram": {"core_mb": 80.0, "job_peak_mb": 900.0}})
        page = render_settings(self.org)
        self.assertIn("in use: 3.5 GB", page)
        self.assertIn("in use: 900 MB", page)

    def test_fence_is_shown_read_only_with_its_path_and_escaped(self) -> None:
        fence = self.org.paths.state / "fence.json"
        fence.write_text('{"fenced_roots": ["C:\\\\<script>x</script>"]}', encoding="utf-8")
        page = render_settings(self.org)
        self.assertIn(html.escape(str(fence)), page)
        self.assertNotIn("<script>x</script>", page)
        self.assertNotRegex(page, re.compile(r"<(textarea|input)[^>]*fence", re.IGNORECASE))

    def test_save_reset_and_membrane_routes(self) -> None:
        self.assertEqual(self.post("/api/options", {"memory_gb": 9, "job_limit_mb": 4096})[0], 200)
        self.assertEqual(read_options(self.org.paths.options)["memory_gb"], 9)
        self.assertEqual(self.post("/api/options", {"process_limit_mb": 8000})[0], 400)
        self.assertEqual(self.post("/api/options/reset", {"name": "memory_gb"})[0], 200)
        self.assertNotIn("memory_gb", read_options(self.org.paths.options))
        self.assertEqual(self.post("/api/membrane", {"membrane": "sealed"})[0], 200)
        self.assertEqual(read_permissions(self.org.paths.permissions)["membrane"], "sealed")
        self.assertEqual(self.post("/api/membrane", {"membrane": "open"})[0], 400)

    def test_home_links_to_settings_and_has_no_options_panel(self) -> None:
        page = self.get("/")[1].decode("utf-8")
        self.assertIn('href="/settings"', page)
        self.assertNotIn("saveOptions", page)

    def test_no_em_or_en_dash_in_any_page(self) -> None:
        for path in ("/", "/journal", "/settings"):
            page = self.get(path)[1].decode("utf-8")
            self.assertNotIn("\u2014", page)
            self.assertNotIn("\u2013", page)


class StaticTextTests(unittest.TestCase):
    def test_no_em_or_en_dash_in_files_this_fix_touched(self) -> None:
        from org_helpers import PROJECT
        names = ["core/wake.py", "core/tools.py", "core/lanes.py", "core/llm.py", "core/dashboard.py", "core/dashboard_pages.py", "core/settings.py",
                 "core/runner.py", "core/config.json", "start.ps1", "stop.ps1"]
        for name in names:
            text = (PROJECT / name).read_text(encoding="utf-8")
            self.assertNotIn("\u2014", text, name)
            self.assertNotIn("\u2013", text, name)


if __name__ == "__main__":
    unittest.main()
