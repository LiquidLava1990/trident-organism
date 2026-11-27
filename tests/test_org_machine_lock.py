"""Executables the core starts are never set from the dashboard or placed where the organism can write,
and every POST carries the dashboard's per-start token."""

from __future__ import annotations

import json
import unittest

from org_helpers import make_project, temp_dir

from test_org_wakefix_dashboard import DashboardTestBase, raw_request

from core.dashboard import render_settings
from core.errors import ConfigError, OptionError
from core.settings import OPTION_SPECS, load_settings, read_options, reset_option, write_options

MACHINE_KEYS = [name for name, spec in OPTION_SPECS.items() if spec.group == "Machine"]


class MachineGroupReadOnlyTests(DashboardTestBase):
    def test_saving_python_exe_from_the_dashboard_is_refused(self) -> None:
        status, data = self.post("/api/options", {"python_exe": "C:\\Windows\\notepad.exe"})
        self.assertEqual(status, 400)
        self.assertIn("core/config.json", data.decode("utf-8"))
        self.assertNotIn("python_exe", read_options(self.org.paths.options))
        self.assertEqual(self.post("/api/options/reset", {"name": "git_exe"})[0], 400)

    def test_machine_rows_are_shown_read_only(self) -> None:
        page = render_settings(self.org)
        for name in MACHINE_KEYS:
            self.assertIn(f'data-opt="{name}" data-readonly="true"', page)
            self.assertNotIn(f'data-reset="{name}"', page)
        self.assertIn("edit core\\config.json by hand", page)

    def test_options_file_cannot_carry_a_machine_key(self) -> None:
        self.org.paths.options.write_text(json.dumps({"git_exe": "C:\\evil\\git.exe", "max_lanes": 3}), encoding="utf-8")
        self.assertEqual(read_options(self.org.paths.options), {"max_lanes": 3})
        with self.assertRaises(OptionError):
            write_options(self.org.paths.options, {"node_exe": ""})
        with self.assertRaises(OptionError):
            reset_option(self.org.paths.options, "python_exe")


class ExecutableLocationTests(unittest.TestCase):
    def test_a_config_executable_inside_the_body_state_or_sandbox_is_refused_at_load(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        raw = json.loads(paths.config_file.read_text(encoding="utf-8"))
        for key, folder in (("python_exe", "body\\self\\python.exe"), ("git_exe", "state\\git.exe"), ("node_exe", "sandbox\\node.exe")):
            changed = raw | {"external": raw["external"] | {key: str(paths.root / folder)}}
            paths.config_file.write_text(json.dumps(changed), encoding="utf-8")
            with self.assertRaises(ConfigError, msg=key) as caught:
                load_settings(paths.config_file)
            self.assertIn(f"external.{key}", str(caught.exception))
            self.assertIn("core/config.json", str(caught.exception))


class PostTokenTests(DashboardTestBase):
    def post_with(self, path: str, body: object, token: str | None) -> int:
        data = json.dumps(body).encode()
        token_line = f"X-Organism-Token: {token}\r\n" if token is not None else ""
        head = (f"POST {path} HTTP/1.1\r\nHost: {self.host}\r\nOrigin: {self.origin}\r\nContent-Type: application/json\r\n"
                f"{token_line}{self.cookie}Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
        return raw_request(self.board.port, head.encode() + data)[0]

    def test_post_without_the_token_is_refused_and_with_it_accepted(self) -> None:
        self.assertEqual(self.post_with("/api/pause", {}, None), 403)
        self.assertEqual(self.post_with("/api/pause", {}, "wrong-token"), 403)
        self.assertFalse(self.org.paths.stop_flag.exists())
        self.assertEqual(self.post_with("/api/pause", {}, self.board.token), 200)
        self.assertTrue(self.org.paths.stop_flag.exists())

    def test_the_token_is_in_both_pages_and_new_per_start(self) -> None:
        for path in ("/", "/settings"):
            self.assertIn(self.board.token, self.get(path)[1].decode("utf-8"))
        from core.dashboard import Dashboard
        other = Dashboard(self.org, port=0)
        self.addCleanup(other.stop)
        self.assertNotEqual(other.token, self.board.token)


if __name__ == "__main__":
    unittest.main()
