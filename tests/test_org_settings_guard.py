"""Option combinations the supervisor depends on (B-5), executables outside every folder the organism can
reach (R-3), and a dashboard host the Host check knows."""

from __future__ import annotations

import json
import unittest

from org_helpers import make_project, temp_dir

from core import tuning
from core.errors import ConfigError, OptionError
from core.settings import load_settings, validate_options, write_options

TIDY_OPTIONS = ("tidy_reflex", "tidy_at", "tidy_gap")


class WatchdogGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        self.paths.state.mkdir()
        self.base = load_settings(self.paths.config_file)

    def test_a_watchdog_shorter_than_the_longest_step_is_refused_naming_both(self) -> None:
        with self.assertRaises(OptionError) as caught:
            write_options(self.paths.options, {"watchdog_stale_minutes": 5}, self.base)
        message = str(caught.exception)
        self.assertIn("watchdog_stale_minutes", message)
        self.assertIn("run_timeout_max_s", message)  # a model call keeps the heartbeat fresh, so its time is not a step here
        self.assertIn("300", message)

    def test_raising_a_step_past_the_watchdog_is_refused(self) -> None:
        with self.assertRaises(OptionError) as caught:
            write_options(self.paths.options, {"check_timeout_s": 3600}, self.base)
        self.assertIn("check_timeout_s", str(caught.exception))
        write_options(self.paths.options, {"watchdog_stale_minutes": 90, "check_timeout_s": 3600}, self.base)

    def test_the_defaults_hold_together(self) -> None:
        self.assertEqual(write_options(self.paths.options, {"watchdog_stale_minutes": 20}, self.base), {"watchdog_stale_minutes": 20})


class DashboardHostTests(unittest.TestCase):
    def test_only_the_addresses_the_host_check_knows_are_accepted(self) -> None:
        for good in ("127.0.0.1", "localhost"):
            self.assertEqual(validate_options({"dashboard_host": good})["dashboard_host"], good)
        for bad in ("127.0.0.2", "::1", "0.0.0.0"):
            with self.assertRaises(OptionError, msg=bad):
                validate_options({"dashboard_host": bad})


class ExecutableReachTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        self.paths.state.mkdir()
        self.raw = json.loads(self.paths.config_file.read_text(encoding="utf-8"))
        self.outside = temp_dir(self, "x")

    def configure(self, executable: str) -> None:
        self.paths.config_file.write_text(json.dumps(self.raw | {"external": self.raw["external"] | {"git_exe": executable}}), encoding="utf-8")

    def test_an_executable_in_a_granted_root_is_refused(self) -> None:
        granted = self.outside / "granted"
        (self.paths.state / "granted_roots.json").write_text(json.dumps([str(granted)]), encoding="utf-8")
        self.configure(str(granted / "git.exe"))
        with self.assertRaises(ConfigError) as caught:
            load_settings(self.paths.config_file)
        self.assertIn("external.git_exe", str(caught.exception))

    def test_an_executable_behind_the_fence_is_refused(self) -> None:
        fenced = self.outside / "fenced"
        (self.paths.state / "fence.json").write_text(json.dumps({"fenced_roots": [str(fenced)], "fenced_patterns": []}), encoding="utf-8")
        self.configure(str(fenced / "git.exe"))
        with self.assertRaises(ConfigError) as caught:
            load_settings(self.paths.config_file)
        self.assertIn("fence", str(caught.exception))

    def test_an_executable_elsewhere_is_accepted(self) -> None:
        (self.paths.state / "fence.json").write_text(json.dumps({"fenced_roots": [], "fenced_patterns": []}), encoding="utf-8")
        self.configure(str(self.outside / "tools" / "git.exe"))
        self.assertEqual(load_settings(self.paths.config_file).external.git_exe, str(self.outside / "tools" / "git.exe"))


class TidyOptionTests(unittest.TestCase):
    """P-58 B1: the TIDY reflex's three owner options."""

    def test_tidy_options_load_with_defaults(self) -> None:
        urges = load_settings(make_project(temp_dir(self) / "proj").config_file).urges
        self.assertEqual((urges.tidy_reflex, urges.tidy_at, urges.tidy_gap), (True, 60, 10))

    def test_tidy_options_are_owner_only(self) -> None:
        for name in TIDY_OPTIONS:
            self.assertFalse(tuning.is_tunable(name), name)
        chosen = {"tidy_at": 10, "tidy_gap": 1000, "tidy_reflex": False}
        self.assertEqual(validate_options(chosen), chosen)
        for bad in ({"tidy_at": 9}, {"tidy_at": 100001}, {"tidy_gap": 0}, {"tidy_gap": 1001}):
            with self.assertRaises(OptionError, msg=str(bad)):
                validate_options(bad)


if __name__ == "__main__":
    unittest.main()
